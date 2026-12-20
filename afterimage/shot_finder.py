"""Ranked candidates are separate from the chronological evidence timeline."""
from contextlib import closing
from threading import Event

from PySide6.QtCore import QStringListModel, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QAbstractItemView, QDialog, QLineEdit, QListView, QSizePolicy

from . import board, cinema, library as lib
from .timeline import clock_range
from .ui import background, box, button, combo, label, panel


class ShotFinder(QDialog):
    def __init__(self, page, filters):
        super().__init__(page)
        self.page, self.scope, self.filters = page, page.scope, filters
        self.ref = None
        self.items = []
        self.image = QPixmap()
        self.setWindowTitle(f"找镜头  ·  {self.scope.title}  ·  {self.scope.description()}")
        self.resize(1000, 595)
        self.words = QLineEdit(page.filter.text().strip())
        self.words.setPlaceholderText("例如  人很小，周围大片留白，突然切到眼睛特写")
        self.words.setClearButtonEnabled(True)
        self.words.returnPressed.connect(self.search)
        self.words.textChanged.connect(self.reset)
        self.shift = combo([("不限位移", None), ("多处一起移动", "any"),
                            *(("画面内容" + name, key) for key, name in cinema.SHIFTS.items() if key != "any")])
        self.shift.setToolTip("按多处画面内容的位移查找。比如镜头向下时，背景常向上移动。可以不输入文字。")
        self.shift.currentIndexChanged.connect(self.reset)
        self.cancel = Event()
        self.finished.connect(lambda _: self.cancel.set())
        self.go = button("找镜头", self.search, "primary")
        self.text_only = button("只按文字重找", self.without_shift, "link")
        self.count = label("", "small")
        self.list = QListView()
        self.list.setModel(QStringListModel(self))
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setUniformItemSizes(True)
        self.list.setStyleSheet("QListView {border:none;} QListView::item {padding:10px 5px;}"
                                "QListView::item:selected {background:#ddf3ed; color:#0f4f47;}")
        self.list.selectionModel().currentChanged.connect(self.preview)
        self.list.doubleClicked.connect(lambda: self.accept() if self.ref else None)
        self.caption = label("", "h2", True)
        self.photo = label()
        self.photo.setMinimumSize(330, 160)
        self.photo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.photo.setAlignment(Qt.AlignCenter)
        self.photo.setStyleSheet("background:#101921;color:#b9c9d1;border-radius:6px;")
        self.photo.resizeEvent = lambda _: self.display()
        self.photo.mousePressEvent = lambda _: self.zoom()
        self.photo.setCursor(Qt.PointingHandCursor)
        self.excerpt = label("", "", True)
        self.hint = label("", "muted", True)
        self.jump = button("查看原记录和前后", self.accept, "primary")
        left = panel(self.count, self.list, margin=12)
        left.setFixedWidth(254)
        right = panel(self.caption, self.photo, self.excerpt, self.hint, margin=12, gap=7)
        right.layout().setStretch(1, 1)
        self.foot = label("", "muted", True)
        self.foot.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout = box(box(self.words, self.shift, self.go), box(left, right),
                     box(self.foot, self.text_only, button("关闭", self.reject), self.jump), vertical=True)
        layout.setContentsMargins(18, 18, 18, 18)
        self.setLayout(layout)
        page.through.textChanged.connect(self.reject)
        self.reset()
        saved = page.last_shift_search
        if saved and page.anchor and saved[0] == self.key():
            self.search_key, direction, items, count = saved
            self.shift.setCurrentIndex(self.shift.findData(direction))
            self.populate(items)
            self.count.setText(count)
        elif self.words.text().strip():
            self.search()

    def key(self):
        db = self.page.db
        return (self.scope, self.words.text().strip(), self.filters, db.total_changes,
                db.execute("PRAGMA data_version").fetchone()[0])

    def return_search(self):
        # Keep the last explicit result only within this viewing scope.
        if self.shift.currentData() and self.items:
            return self.search_key, self.shift.currentData(), self.items, self.count.text()

    def reset(self):
        self.list.model().setStringList([])
        self.items = []
        self.count.setText("在所选集数和时间内查找")
        self.ref = None
        self.cells = []
        self.image = QPixmap()
        self.caption.setText("按画面线索找出处")
        self.excerpt.clear()
        self.text_only.setVisible(bool(self.shift.currentData() and self.words.text().strip()))
        if self.shift.currentData():
            self.foot.setText("只列出取样里能测到的位移，可能漏掉镜头。点图放大核实。")
            self.hint.setText("按画面里的内容移动方向查找。镜头向下时，背景常向上移动。主体动作和滚动字幕也可能匹配。")
            self.photo.setText("可直接点“找镜头”，也可加上文字缩小范围")
        else:
            self.foot.setText("按相关程度排列。黄线提示可能的切换。点图放大，再点一格查看取样原图。")
            self.hint.setText("可以描述景别、位置、视角、光线、动作或物件。只查已保存的画面，不会启动模型。")
            self.photo.setText("在上方输入你记得的画面")
        self.jump.setEnabled(False)

    def without_shift(self):
        self.shift.setCurrentIndex(0)
        self.search()

    def search(self):
        words = self.words.text().strip()
        shift = self.shift.currentData()
        if not (words or shift) or not self.go.isEnabled():
            self.words.setFocus()
            return
        self.reset()
        self.photo.setText("正在比对已保存的取样，关闭窗口可停止…" if shift else "正在查找画面…")
        self.search_key = self.key()
        self.shift.setEnabled(False)
        self.text_only.setEnabled(False)
        cancelled = self.cancel.is_set
        self.go.setEnabled(False)
        self.words.setReadOnly(True)
        home, scope, filters = self.page.window.home, self.scope, self.filters

        def read():
            with closing(lib.connect(home, readonly=True)) as db:
                return cinema.find(db, scope, words, limit=None, shift=shift, cancel=cancelled, **filters)

        def ready():
            self.go.setEnabled(True)
            self.shift.setEnabled(True)
            self.text_only.setEnabled(True)
            self.words.setReadOnly(False)
            self.photo.setText("未找到画面，可以少写几个条件再试")

        def show(result):
            if not cancelled():
                self.populate(result["items"])
                if result.get("unreadable"):
                    self.count.setText(f'候选 {len(self.items)} 条 · {result["unreadable"]} 张图不可读')

        background(self, read, show, ready)

    def populate(self, items):
        if self.page.scope is not self.scope:
            self.reject()
            return
        self.items = items
        self.count.setText(f"候选画面   {len(items)} 条")
        self.list.model().setStringList([
            f'{i:02}    第 {r["episode"]} 集   {self.start_time(r)}\n'
            + self.describe(r)
            for i, r in enumerate(items, 1)])
        if items:
            pos = next((i for i, r in enumerate(items) if r["ref"] == self.page.anchor), 0)
            self.list.setCurrentIndex(self.list.model().index(pos))

    @staticmethod
    def start_time(row):
        at = row["shift"]["at"][0] if "shift" in row else row["start"]
        return lib.stamp(at).removeprefix("00:")

    @staticmethod
    def describe(row):
        if delta := row.get("shift"):
            name = cinema.SHIFTS[delta["direction"]]
            a, b = delta["pick"]
            return f"图 {a}、{b}  ·  " + ("较弱线索  ·  " if delta.get("weak") else "") + name
        lead = "相邻两段  ·  " if "next_shot" in row else ""
        return lead + ("、".join(row["matched"][:2 if lead else 3]) or "查看取样跨度")

    def preview(self, index):
        if not index.isValid() or self.page.scope is not self.scope:
            return
        row = self.items[index.row()]
        ep = row["episode"]
        self.ref = row["ref"]
        self.jump.setEnabled(True)
        parts = [row, row["next_shot"]] if "next_shot" in row else [row]
        delta = row.get("shift")
        if delta:
            a, b = (lib.stamp(t).removeprefix("00:") for t in delta["at"])
            title = f"第 {ep} 集  {a} – {b}"
        else:
            title = clock_range((ep, row["start"], ep, parts[-1]["end"]))
        if len(parts) > 1:
            title += "  ·  相邻两段"
        self.caption.setText(title + ("  ·  复核" if row.get("review") else ""))
        passages = [" ".join(p["text"].split()) for p in parts]
        if len(parts) == 2:
            passages = [f"{i:02}   {s}" for i, s in enumerate(passages, 1)]
        self.excerpt.setText("\n".join(passages))
        clues = "  →  ".join("、".join(p["matched"][:3]) for p in parts)
        if "sample_span" in row:
            clues += f'  未标出切换的取样跨度 {row["sample_span"]:.2f} 秒，不能据此认定长镜头'
        check = any(p.get("user_check", {}).get("comment") for p in parts)
        if delta:
            distance = max(abs(delta[k]) for k in ("dx_percent", "dy_percent"))
            clues = f"{self.describe(row)}约 {distance:g}%。人物或文字也会移动，需核对背景。"
        self.hint.setText(("用户有补充，请看原记录。  " if check else "") + "匹配线索   " + clues)
        self.image = QPixmap()
        try:
            data, meta = board.build(self.page.db, self.scope, [p["ref"] for p in parts],
                                     interactive=True, pick=delta["pick"] if delta else ())
            self.cells = [f for group in meta["groups"] for f in group["frames"]]
            self.image.loadFromData(data)
        except (OSError, ValueError):
            self.photo.setText("无法读取关键帧，可查看原记录")
        self.display()

    def display(self):
        if not self.image.isNull():
            self.photo.setPixmap(self.image.scaled(self.photo.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def zoom(self):
        if not self.image.isNull() and self.page.scope is self.scope:
            self.page.enlarge(self.image, self.caption.text(), self.cells)
