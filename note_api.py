"""Stateless annotation requests. No provider switching, tool calls or automatic retries."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import requests

from decision_limits import DecisionBudget, retry_after
from gemini_keys import ENDPOINT, validate_key
from note_sources import compact, slide_image
from note_tasks import schema

MODELS = {"gemini": ("gemini-helium", "gemini-4-hydrogen"),
          "claude": ("claude-haiku-5-5", "claude-haiku-5-5"),
          "openai": ("gpt-6.1-terra", "gpt-6.1-terra")}
OPTIONS = {"claude": (MODELS["claude"][0], "claude-sonnet-5-6"),
           "openai": (MODELS["openai"][0], "gpt-6-luna", "gpt-6.2-sol", "gpt-6.3-astra",
                      "gpt-5.4-mini", "gpt-5.3-codex")}
URLS = {"gemini": ENDPOINT + "/v1beta/interactions",
        "claude": "https://api.anthropic.com/v1/messages",
        "openai": "https://api.openai.com/v1/responses"}
OUTPUT_LIMIT = 24576
GEMINI_OUTPUT_LIMIT = 65536
GEMINI_INPUT_LIMIT = 190_000
IMAGE_RESERVE = 1536


def make_request(provider, model, task, images):
    """No secrets in request bodies, job state or the project cache."""
    prompt = task.prompt(images=bool(images))
    shape = schema(task.audit)
    if provider == "gemini":
        blocks = [dict(type="text", text=prompt)]
        for label, image in images:
            blocks.extend([dict(type="text", text=label),
                           dict(type="image", mime_type="image/jpeg", data=image)])
        return dict(model=model, input=blocks, store=False,
                    generation_config=dict(thinking_level="low", max_output_tokens=GEMINI_OUTPUT_LIMIT),
                    response_format=dict(type="text", mime_type="application/json", schema=shape))
    if provider == "claude":
        blocks = [dict(type="text", text=prompt)]
        for label, image in images:
            blocks.extend([dict(type="text", text=label), dict(type="image", source=dict(
                type="base64", media_type="image/jpeg", data=image))])
        return dict(model=model, messages=[dict(role="user", content=blocks)], max_tokens=OUTPUT_LIMIT,
                    output_config=dict(format=dict(type="json_schema", schema=shape)))
    if provider == "openai":
        blocks = [dict(type="input_text", text=prompt)]
        for label, image in images:
            blocks.extend([dict(type="input_text", text=label), dict(
                type="input_image", image_url="data:image/jpeg;base64," + image)])
        effort = {"reasoning": {"effort": "low"}} if model.startswith("gpt-6") else {}
        return dict(model=model, input=[dict(role="user", content=blocks)], store=False, **effort,
                    max_output_tokens=OUTPUT_LIMIT,
                    text=dict(format=dict(type="json_schema", name="lecture_notes", strict=True, schema=shape)))
    raise ValueError("Choose an annotation provider.")


def response_text(provider, data):
    if provider == "claude":
        if data.get("stop_reason") not in ("end_turn", "stop_sequence"):
            raise ValueError("Claude did not finish this batch. The previous progress is safe.")
        blocks = data.get("content", [])
        kind = "text"
    else:
        if data.get("status") != "completed":
            raise ValueError("Incomplete provider response. The previous progress is safe.")
        if provider == "gemini":
            blocks = [b for step in data.get("steps", []) if step.get("type") == "model_output"
                      for b in step.get("content", [])]
            kind = "text"
        else:
            blocks = [b for step in data.get("output", []) if step.get("type") == "message"
                      for b in step.get("content", [])]
            kind = "output_text"
    text = "".join(b["text"] for b in blocks if b.get("type") == kind)
    if not text.strip():
        raise ValueError("No complete text was returned. Check the provider and model.")
    return text


def input_reserve(task, with_images):
    """Conservative text byte count, JSON/schema allowance and bounded 1024px images."""
    text = task.prompt(images=with_images) + compact(schema(task.audit))
    n = sum(p.page is not None for p in task.packets) if with_images else 0
    # Default Gemini image resolution is ~1,120 tokens per frame. Leave room
    # for the label and per-block overhead. No ultra-high resolution inputs.
    return len(text.encode("utf-8")) + 4096 + IMAGE_RESERVE*n


class NoteAPI:
    def __init__(self, provider, key, *, model="", review_model="", images=True, large=False, wait=None, usage_dir=None):
        if provider not in MODELS:
            raise ValueError("Select Gemini, Claude or OpenAI.")
        validate_key(provider, key)
        for chosen in (model, review_model):
            if chosen and (provider == "gemini" or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,120}", chosen)
                           or key in chosen or chosen.startswith(("sk-", "AIza", "AQ."))):
                raise ValueError("Use preset Gemini models or enter a Claude or OpenAI model ID.")
        self.provider, self._key = provider, key
        draft, review = MODELS[provider]
        self.models = (model or draft, review_model or model or review)
        if large and provider != "gemini":
            raise ValueError("Large API batches require Gemini.")
        self.large = large
        self.images = images
        self.calls = 0
        self.budgets = {}
        if provider == "gemini":
            directory = Path(usage_dir) if usage_dir else Path(__file__).parent
            for name in self.models:
                self.budgets[name] = DecisionBudget(GEMINI_INPUT_LIMIT, 4, directory / f".notes-{name}.sqlite3",
                                                    rpd=20, wait=wait, label=name)

    def _headers(self):
        if self.provider == "gemini":
            return {"x-goog-api-key": self._key, "Api-Revision": "2026-05-20"}
        if self.provider == "claude":
            return {"Authorization": "Bearer " + self._key, "anthropic-version": "2026-10-21"}
        return {"Authorization": "Bearer " + self._key}

    def call(self, task, paths, *, before_send=lambda: None):
        model = self.models[int(task.audit)]
        budget = self.budgets.get(model)
        estimate = input_reserve(task, self.images)
        images = [(p.name, slide_image(paths[p.page.deck], p.page.number))
                  for p in task.packets if self.images and p.page]
        body = make_request(self.provider, model, task, images)
        if budget:
            ticket = budget.reserve(estimate)
        before_send()
        self.calls += 1
        # A session with no netrc auth, redirects, provider overrides or automatic retries.
        try:
            with requests.Session() as session:
                session.trust_env = False
                reply = session.post(URLS[self.provider], json=body, headers=self._headers(),
                                     allow_redirects=False, timeout=(15, 900 if budget else 300))
        except requests.RequestException:
            raise RuntimeError(f"{model} could not be reached. The reserved attempt counts toward quota. "
                               "Resume this batch later or use copy and paste.") from None
        if reply.status_code != 200:
            hint = {400: "Check model support for structured output and images.",
                    401: "Check your API key.", 403: "Check project access and model availability.",
                    404: "Check the API model ID.", 429: "Quota or capacity reached. Wait before resuming."}
            if reply.status_code == 429 and budget:
                delay = retry_after(SimpleNamespace(response=reply))
                budget.account(ticket, estimate, max(62., delay))
            # Never include provider error content. It can echo credentials or prompts.
            raise RuntimeError(f"{model} returned HTTP {reply.status_code}. " +
                               hint.get(reply.status_code, "Resume later or use copy and paste."))
        try:
            data = reply.json()
        except ValueError:
            raise RuntimeError("The provider did not return JSON. Resume later.") from None
        usage = data.get("usage") or {}
        incoming = usage.get("total_input_tokens") or usage.get("input_tokens", 0)
        outgoing = usage.get("total_output_tokens") or usage.get("output_tokens", 0)
        if budget:
            budget.account(ticket, incoming or estimate)
        text = response_text(self.provider, data)
        if self._key in text:
            raise RuntimeError("The reply contains a credential and cannot be saved.")
        return text, dict(provider=self.provider, model=model, input_tokens=incoming, output_tokens=outgoing)
