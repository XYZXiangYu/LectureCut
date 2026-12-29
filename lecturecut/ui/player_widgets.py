"""Qt presentation for the cut inspector and the interactive playback ruler."""

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRect, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QPushButton, QStyledItemDelegate, QStyle, QToolTip, QWidget

MINT = "#5ee4c5"
VIOLET = "#bba5ff"
AMBER = "#f5b578"
TEXT = "#eef2f7"
SOFT = "#a3adbf"
PATHS = {
    "logo": "M3 9v6 M8 4v16 M13 7v10 M18 3v18 M23 10v4",
    "open": "M3 18V5h7l2 3h8v3 M3 19l3-8h16l-3 8z",
    "new": "M4 12h16 M12 4v16",
    "slides": "M2 3h22v15H2z M13 18v4 M7 22h12 M6 7h8 M6 11h13 M6 14h10",
    "crop": "M6 2v16h17 M2 6h16v16",
    "left": "M16 5l-7 7 7 7",
    "right": "M9 5l7 7-7 7",
    "check": "M4 13l6 6L22 5",
    "key": "M12 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0 M12 12h11v3 M19 12v4 M6 12h.2",
    "copy": "M8 8h13v13H8z M5 16H3V3h13v2",
    "save": "M5 3h11l5 5v13H3V3h2 M8 3v6h8V3 M8 21v-8h8v8",
    "export": "M12 3v12 M7 10l5 5 5-5 M4 15v6h16v-6",
    "undo": "M9 5l-6 6 6 6 M4 11h10q7 0 7 8",
    "redo": "M15 5l6 6-6 6 M20 11H10q-7 0-7 8",
    "play": "M6 4l14 8-14 8z",
    "pause": "M6 5h4v14H6z M14 5h4v14h-4z",
    "back": "M11 5l-8 7 8 7z M21 5l-8 7 8 7z",
    "forward": "M3 5l8 7-8 7z M13 5l8 7-8 7z",
    "replay": "M4 4v6h6 M4 10a8.5 8.5 0 1 1 1 7 M12 8v5l3 2",
    "volume": "M3 9h4l5-4v14l-5-4H3z M16 8q4 4 0 8 M19 5q7 7 0 14",
    "mute": "M3 9h4l5-4v14l-5-4H3z M16 9l6 6 M22 9l-6 6",
    "full": "M3 9V3h6 M15 3h6v6 M21 15v6h-6 M9 21H3v-6",
    "captions": "M2 5h20v14H2z M6 11h2 M11 11h6 M6 15h6 M15 15h3",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
    "cut": "M4 8a3 3 0 1 1 6 0 3 3 0 1 1-6 0 M4 17a3 3 0 1 1 6 0 3 3 0 1 1-6 0 M9 10l12 10 M9 15L21 4",
    "close": "M5 5l14 14 M5 19L19 5",
    "auto": "M12 2l2.7 7.3L22 12l-7.3 2.7L12 22l-2.7-7.3L2 12l7.3-2.7z",
}

STYLE = """
QWidget { color:#edf1f7; font: 13px "Segoe UI"; }
QMainWindow, #root { background:#101318; }
#top { background:#171b22; border-bottom:1px solid #2c333d; }
#brand { font-weight:700; font-size:17px; }
#title { font-weight:600; font-size:14px; }
#sub, #stamp { color:#a3adbf; font-size:12px; }
#stamp { font-family:Consolas; font-size:13px; }
#saved { color:#5ee4c5; font-weight:600; }
#review, #panel { background:#191e26; border:1px solid #2b333e; border-radius:12px; }
#divider { background:#303844; }
QPushButton, QComboBox, QLineEdit, QDoubleSpinBox, QSpinBox {
    background:#252c37; border:1px solid #343d4c; border-radius:7px;
    padding:6px 10px; font-weight:500;
}
QPushButton:hover, QComboBox:hover {background:#323c4a;}
QPushButton:pressed {background:#414d5c;}
QPushButton:disabled {color:#738094; background:transparent; border-color:#303844;}
QPushButton:checked {background:#284b48; border-color:#386d65; color:#8defd7;}
QPushButton#flat {background:transparent; border:0px; padding:4px;}
QPushButton#flat:hover {background:#2c3542;}
QPushButton#flat:checked {background:#284b48;}
QPushButton#primary, QPushButton#play {background:#5ee4c5; color:#0a2b26; border:none; font-weight:600;}
QPushButton#primary:hover, QPushButton#play:hover {background:#8af1d9;}
QPushButton#play {border-radius:20px; padding:0px;}
QPushButton#primary:disabled {background:#284b48; color:#83c2b5;}
QPushButton#tab {background:transparent; border:0px; padding:6px; color:#adb7c9;}
QPushButton#tab:checked {background:#303845; color:white; font-weight:600;}
QPushButton#tab:hover {color:#5ee4c5;}
QLineEdit, QDoubleSpinBox, QSpinBox { background:#12171f; border-color:#343d4b; padding:6px; }
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus {border:1px solid #5ee4c5;}
QMenu { background:#202733; border:1px solid #343d4b; padding:5px; }
QMenu::item { padding:6px 16px; }
QMenu::item:selected { background:#355650; }
QComboBox {padding:5px 8px;}
QComboBox QAbstractItemView {background:#232a34; selection-background-color:#355650; padding:4px;}
QListView {background:transparent; border:0px; outline:0px;}
QScrollBar:vertical {background:transparent; width:8px;}
QScrollBar::handle:vertical {background:#3e4859; min-height:30px; border-radius:4px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0px;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
QSplitter::handle {background:#101318;}
QProgressBar {background:#353f4d; border:0px; border-radius:4px;}
QProgressBar::chunk {background:#5ee4c5; border-radius:4px;}
QSlider {background:transparent;}
QSlider::groove:horizontal {background:#3a4351; border-radius:2px; height:4px;}
QSlider::sub-page:horizontal {background:#5ee4c5; border-radius:2px;}
QSlider::handle:horizontal {background:#d9fff6; border-radius:6px; width:12px; margin:-4px 0;}
QSlider::sub-page:horizontal:disabled, QSlider::handle:horizontal:disabled {background:#667283;}
QCheckBox {spacing:7px; font-weight:600;}
QCheckBox::indicator {width:15px; height:15px; border-radius:4px; background:#262e39; border:1px solid #5c697d;}
QCheckBox::indicator:checked {background:#5ee4c5; border:3px solid #355b57; width:11px; height:11px;}
QToolTip {color:#edf1f7; background:#252e3c; border:1px solid #495568; padding:5px;}
QMessageBox, QFileDialog {background:#191e26;}
"""


def icon(name, color=TEXT):
    fill = color if name in ("play", "pause", "back", "forward") else "none"
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 26 24">'
           f'<path d="{PATHS[name]}" stroke="{color}" stroke-width="1.8" '
           f'stroke-linecap="round" stroke-linejoin="round" fill="{fill}"/></svg>')
    pix = QPixmap(52, 48)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pix)


def move_video_option():
    option = QCheckBox("Move the original video into this folder")
    option.setChecked(True)
    option.setToolTip("Uncheck if another project needs the video at its current path. Audio-only files stay in place.")
    return option


class _SpeedInput(QLineEdit):
    def mousePressEvent(self, event):
        replace = event.button() == Qt.LeftButton and not self.isModified() and not self.hasSelectedText()
        super().mousePressEvent(event)
        if replace:
            self.selectAll()


class PlaybackSpeed(QComboBox):
    """Keep the last committed speed available while the user edits the text."""

    speedChanged = Signal()

    def __init__(self):
        super().__init__()
        self.value = 1.0
        self.setLineEdit(_SpeedInput())
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setCompleter(None)
        self.addItems(["0.5×", "0.75×", "1×", "1.25×", "1.5×", "1.75×", "2×"])
        self.setCurrentIndex(2)
        self.setMinimumWidth(94)
        self.setAccessibleName("Playback speed")
        self.setToolTip("Choose a speed or type 0.25–4 and press Enter. Export is unchanged.")
        self.lineEdit().setStyleSheet("border: none; background: transparent; padding: 0;")
        self.lineEdit().editingFinished.connect(self.commit)
        self.lineEdit().returnPressed.connect(self.clearFocus)
        self.currentIndexChanged.connect(self.commit)

    def commit(self):
        text = self.currentText().strip().lower().removesuffix("×").removesuffix("x")
        try:
            speed = float(text.replace(",", "."))
        except ValueError:
            speed = None
        if speed is None or not 0.25 <= speed <= 4:
            self.setEditText(f"{self.value:g}×")
            QToolTip.showText(self.mapToGlobal(self.rect().bottomLeft()),
                              "Enter a speed from 0.25× to 4×.", self)
            return
        label = f"{speed:g}×"
        # A custom value must leave its previous preset selectable.
        with QSignalBlocker(self):
            self.setCurrentIndex(self.findText(label))
            self.setEditText(label)
        if speed != self.value:
            self.value = speed
            self.speedChanged.emit()


def button(text, fn, glyph=None, tip=None, style="", color=TEXT):
    b = QPushButton(text)
    b.setObjectName(style)
    if glyph:
        b.setIcon(icon(glyph, color))
        b.setIconSize(QSize(19, 18))
    b.setMinimumHeight(32)
    b.setFocusPolicy(Qt.NoFocus)
    b.setCursor(Qt.PointingHandCursor)
    b.setToolTip(tip or text)
    b.setAccessibleName(tip or text)
    b.clicked.connect(fn)
    return b


def stamp(seconds, precise=False):
    whole, cs = divmod(max(0, round(seconds*100)), 100)
    # Frame arithmetic can put an exact second a few ulps below its boundary.
    m, s = divmod(whole if precise else max(0, int(seconds + 1e-8)), 60)
    h, m = divmod(m, 60)
    value = f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"
    return value + f".{cs:02}" if precise else value


def time_range(start, end):
    a, b = stamp(start, True), stamp(end, True)
    return a if a == b else f"{a}–{b}"


class Ruler(QWidget):
    """The rail always seeks in the current playback clock. Ticks are edit joins."""
    seek = Signal(float)

    def __init__(self):
        super().__init__()
        self.setFixedHeight(34)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.value = 0.
        self.duration = 1.
        self.marks = []
        self.drag = None

    def position(self, t):
        if self.value != t:
            self.value = t
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        length = max(1, self.width() - 14)
        x = lambda v: round(7 + length * min(1., max(0., v / self.duration)))
        pos = x(self.value if self.drag is None else self.drag)
        p.fillRect(7, 17, length, 5, QColor("#424c5e"))
        p.fillRect(7, 17, pos - 7, 5, QColor(MINT))
        for a, b, semantic in self.marks:
            y = 2 if semantic else 9
            p.fillRect(x(a), y, max(2 if semantic else 1, x(b)-x(a)), 5,
                       QColor(VIOLET if semantic else AMBER))
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#0c2123"), 1))
        p.setBrush(QColor("#ecfffa"))
        p.drawEllipse(QRectF(pos-6, 13, 12, 12))

    def at(self, event):
        return min(1., max(0., (event.position().x()-7) / max(1, self.width()-14))) * self.duration

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag = self.at(event)
            self.update()

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.drag = self.at(event)
            self.update()
        QToolTip.showText(event.globalPosition().toPoint(), stamp(self.at(event)), self)

    def mouseReleaseEvent(self, event):
        if self.drag is not None:
            self.drag = None
            self.seek.emit(self.at(event))


class Rows(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.current = None

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and index.row() < len(self.rows):
            row = self.rows[index.row()]
            if role in (Qt.DisplayRole, Qt.ToolTipRole):
                edited = time_range(row["edited_start"], row["edited_end"])
                original = time_range(row["start"], row["end"])
                times = f"Edited {edited}    Original {original}"
                return "\n".join(filter(None, (times, row["label"], row["text"])))
            if role == Qt.UserRole:
                return row


class RowPainter(QStyledItemDelegate):
    def sizeHint(self, option, index):
        row = index.data(Qt.UserRole)
        if not row or row["silence"]:
            return QSize(1, 40)
        w = max(120, self.parent().viewport().width() - 33)
        metrics = QFontMetrics(QFont("Segoe UI", 10))
        rect = metrics.boundingRect(QRect(0, 0, w, 5000), Qt.TextWordWrap, row["text"])
        overhead = 31 if row.get("transcript_only") else 41
        return QSize(1, overhead + rect.height())

    def paint(self, p, option, index):
        row = index.data(Qt.UserRole)
        if not row:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = option.rect.adjusted(1, 2, -4, -2)
        selected = option.state & QStyle.State_Selected
        hover = option.state & QStyle.State_MouseOver
        playing = index.model().current == row["uid"]
        removed = row["active"]
        color = (AMBER if row["silence"] else VIOLET) if removed else (
            MINT if playing or row["restored"] else AMBER if row["review"] else SOFT)
        p.setPen(Qt.NoPen)
        if removed or selected or hover or playing or row["silence"]:
            if removed:
                bg = "#382e27" if row["silence"] else "#302b43"
            else:
                bg = "#203a39" if playing else "#292f3a" if selected else "#222932"
            p.setBrush(QColor(bg).lighter(115 if hover else 100))
            if selected:
                p.setPen(QPen(QColor(color if removed else "#627988"), 1))
            p.drawRoundedRect(r, 7, 7)
        if playing or selected or row["restored"] or removed:
            p.fillRect(r.x()+5, r.y()+8, 3, r.height()-16, QColor(color))
        compact = row.get("transcript_only")
        header = QRect(r.x()+15, r.y()+1 if compact else r.y()+3, r.width()-26, 19 if compact else 23)
        if row["silence"]:
            header.setHeight(r.height()-6)
        p.setFont(QFont("Consolas", 10))
        edited, original = stamp(row["edited_start"]), stamp(row["start"])
        p.setPen(QColor(MINT))
        p.drawText(header, Qt.AlignLeft | Qt.AlignVCenter, edited)
        p.setPen(QColor(SOFT))
        if not compact:
            p.drawText(header, Qt.AlignRight | Qt.AlignVCenter, original)
        if row["label"]:
            metrics = p.fontMetrics()
            middle = header.adjusted(metrics.horizontalAdvance(edited) + 7, 0,
                                     -metrics.horizontalAdvance(original) - 7, 0)
            p.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
            p.setPen(QColor(color))
            title = row["label"]
            if p.fontMetrics().horizontalAdvance(title) > middle.width():
                title = title.replace(" removed", "").replace("   ·   ", " · ")
            p.drawText(middle, Qt.AlignCenter,
                       p.fontMetrics().elidedText(title, Qt.ElideMiddle, middle.width()))
        if row["text"]:
            p.setFont(QFont("Segoe UI", 10))
            p.setPen(QColor("#d8cfee" if removed else TEXT))
            body = r.adjusted(15, 20, -12, -4) if compact else r.adjusted(15, 25, -12, -6)
            p.drawText(body, Qt.TextWordWrap | Qt.AlignTop, row["text"])
        p.restore()
