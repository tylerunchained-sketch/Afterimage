"""Optional portrait browser. Checking a picture is separate from looking at it."""
import sqlite3
from contextlib import closing
from io import BytesIO

from PIL import Image
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
)

from . import annotations as user
from . import library as lib
from . import portrait_setup, portraits, roster
from .characters import Frame, confirm_exclusion, tagged, visibility_field
from .ui import background, box, button, combo, error, label, panel

PAGE = 12
HINTS = {"similar": "相似图", "weak": "相似依据较弱", "suggestion": "建议补图",
         "appearance": "身体外观待核对", "continuity": "相邻画面待核对"}
PRIORITIES = {"conflict": "难区分", "borderline": "相似度偏低", "angle": "外观有差异"}


def _page(home, scope, params):
    with closing(lib.connect(home, readonly=True)) as db:
        result = portraits.find(db, scope, **params)
        pictures = []
        for item in result["items"]:
            try:
                data = portraits.picture_bytes(db, scope, item)
                pic = Image.open(BytesIO(data)).convert("RGB")
                w, h = pic.size
                a, b, c, d = item["box"]
                pad = max((c-a)*w, (d-b)*h)*.15
                icon = pic.crop((max(0, a*w-pad), max(0, b*h-pad), min(w, c*w+pad), min(h, d*h+pad)))
                icon.thumbnail((112, 84))
                thumb = BytesIO()
                icon.save(thumb, "PNG")
                pictures.append((data, thumb.getvalue()))
            except (OSError, ValueError):
                pictures.append(None)
        return result, pictures


class RosterDialog(QDialog):
    def __init__(self, browser):
        super().__init__(browser)
        self.browser = browser
        self.setWindowTitle("角色候选名单")
        self.resize(460, 525)
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("输入要添加的名字")
        self.entry.returnPressed.connect(self.add)
        self.hidden = QCheckBox("查看已移除")
        self.hidden.toggled.connect(self.refresh)
        self.names = QListWidget()
        self.names.setSpacing(3)
        self.names.itemDoubleClicked.connect(lambda *_: self.choose())
        self.change = button("从名单移除", self.toggle)
        self.use = button("选用名字", self.choose, "primary")
        layout = box(label("按字幕提及次数排序", "h2"),
                     label("同一时段只计一次。增删立即保存，仅影响这部作品的候选名单，不改角色标记。", "muted", True),
                     box(self.entry, button("添加", self.add)), self.names,
                     box(self.hidden, None, self.change), box(None, button("关闭", self.reject), self.use),
                     vertical=True)
        layout.setContentsMargins(16, 16, 16, 16)
        self.setLayout(layout)
        self.refresh()

    def refresh(self, *_):
        hidden = self.hidden.isChecked()
        old = self.names.currentRow()
        self.names.clear()
        if hidden:
            rows = [(n, None) for n, show in roster.overrides(self.browser.page.db, self.browser.scope).items()
                    if not show]
        else:
            rows = self.browser.roster
        for name, count in rows:
            suffix = f"{count} 次" if count else "手动添加"
            item = QListWidgetItem(name if hidden else f"{name}    ·    {suffix}")
            item.setData(Qt.UserRole, name)
            self.names.addItem(item)
        if rows:
            self.names.setCurrentRow(max(0, min(old, len(rows)-1)))
        self.change.setText("恢复到名单" if hidden else "从名单移除")
        self.change.setEnabled(bool(rows))
        self.use.setEnabled(bool(rows) and not hidden)

    def write(self, name, include):
        browser = self.browser
        try:
            if browser.page.scope != browser.scope:
                raise ValueError("观看范围已变化，请重新打开。")
            roster.edit(browser.page.db, browser.scope, name, include)
            browser.refresh_roster()
        except (ValueError, sqlite3.Error) as exc:
            error(self, exc)
            return False
        self.refresh()
        return True

    def add(self):
        name = self.entry.text().strip()
        if self.write(name, True):
            self.entry.clear()
            self.hidden.setChecked(False)
            self.names.setCurrentRow(next(i for i, row in enumerate(self.browser.roster) if row[0] == name))

    def toggle(self):
        if item := self.names.currentItem():
            self.write(item.data(Qt.UserRole), self.hidden.isChecked())

    def choose(self):
        if self.use.isEnabled() and self.names.currentItem():
            self.chosen = self.names.currentItem().data(Qt.UserRole)
            self.accept()


class PortraitBrowser(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.setWindowTitle("认识角色")
        self.page, self.scope = page, page.scope
        self.home = lib.home_of(page.db)
        self.offset, self.changed, self.jump = 0, False, None
        self.query = None
        self.batches = []
        self.continuous = False
        self.items, self.pictures = [], []
        self.gallery = combo([("浏览未标记画面", None)])
        self.name = combo()
        self.name.setEditable(True)
        self.name.setInsertPolicy(QComboBox.NoInsert)
        self.name.lineEdit().setPlaceholderText("输入名字或选已有名字")
        self.counts = {name: len(rows) for name, rows in user.gallery(page.db, self.scope).items()}
        self.last_name = None
        for name in self.counts:
            self.gallery.addItem("按角色查找 · " + name, name)
            self.name.addItem(name)
        self.name.setCurrentIndex(-1)
        self.quick = [button("", lambda i=i: self.choose_name(self.roster[i][0])) for i in range(4)]
        for action in self.quick:
            action.setStyleSheet("QPushButton {padding:3px 8px; color:#175e53;}")
        self.manage_names = button("编辑名单…", self.edit_roster, "link")
        self.manage_names.setStyleSheet("QPushButton {padding:3px 6px;}")
        self.roster_hint = label("没有高频称呼，可手动添加", "muted")
        roster.ensure(page.db, self.scope)
        self.refresh_roster()
        names = box(label("字幕候选", "muted"), *self.quick, self.roster_hint, None, self.manage_names, gap=6)
        self.gallery.setMaximumWidth(235)
        self.name.setMinimumWidth(110)
        self.name.setMaximumWidth(230)
        self.cue = QLineEdit()
        self.cue.setPlaceholderText("字幕中的称呼")
        self.cue.setToolTip("查找称呼出现前后 4 秒的画面。被叫到的人可能在画外。")
        self.bilingual = QCheckBox("双语匹配")
        self.bilingual.setChecked(True)
        self.bilingual.setToolTip("用当前范围内同时出现的中日字幕找日文原字。取消勾选后点查找，仅查输入的称呼。")
        self.words = QLineEdit()
        self.words.setPlaceholderText("动作或画面特征")
        for control in (self.cue, self.words):
            control.setClearButtonEnabled(True)
            control.returnPressed.connect(self.search)
        self.method = combo([("优先补图", "suggest"), ("找相似图", None),
                             ("扩大范围", "wider"), ("找弱线索", "leads")])
        self.method.setToolTip("优先补图会挑出难区分或外观不同的候选。找相似图用于查找已有参考能识别的画面。")
        self.method.setEnabled(False)
        self.method.activated.connect(self.mode)
        self.gallery.activated.connect(self.mode)
        self.go = button("查找", self.search, "primary")
        self.progress = label("", "h2", True)
        self.advice = label("", "muted", True)
        self.switch = button("优先补图", self.switch_search, "link")
        self.switch.hide()
        guide_row = box(box(self.progress, self.advice, vertical=True, gap=3), self.switch)
        guide_row.setStretch(0, 1)
        guide = panel(guide_row, margin=8)
        guide.setStyleSheet("QFrame#panel {background:#e6f4f0;border:1px solid #cce7df;} QLabel#h2 {color:#115e52;}")
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setMovement(QListView.Static)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setIconSize(QSize(112, 84))
        self.grid.setGridSize(QSize(146, 118))
        self.grid.setMinimumWidth(310)
        self.grid.currentRowChanged.connect(self.preview)
        self.grid.itemChanged.connect(self.check_changed)
        self.back = button("上一页", lambda: self.turn(-1), "link")
        self.next = button("下一页", self.skip, "link")
        self.status = label("", "muted", True)
        self.photo = Frame(True)
        self.photo.setMinimumHeight(150)
        self.photo.picked.connect(self.reposition)
        self.photo.setToolTip("点击图中其他位置可调整金圈并勾选本图。确认或排除后才会保存。")
        self.caption = label("", "muted", True)
        self.caption.setMinimumHeight(45)
        self.visible_from = visibility_field(self.scope)
        self.save = button("确认勾选", self.confirm, "primary")
        self.exclude = button("排除勾选…", lambda: self.confirm(exclude=True))
        for action in (self.save, self.exclude):
            action.setStyleSheet("QPushButton {padding:7px 6px;}")
        self.exclude.setToolTip("明确指出勾选图中金圈所指的对象不是所填角色，可撤回。")
        self.open = button("回看这一刻", self.locate)
        self.reject_one = button("排除这张", self.toggle_negative, "link")
        self.reject_one.setToolTip("将当前金圈列入待排除，和勾选的参考一起保存。再点一次取消。")
        self.note = label("", "small", True)
        filters = box(self.gallery, self.method, self.cue, self.bilingual, self.words, self.go)
        self.build = button("补建角色索引…", self.backfill)
        left = panel(box(label("候选画面", "h2"), self.build, None, self.back, self.next), self.grid, self.status, margin=12)
        right = panel(box(label("核对位置", "h2"), None, self.reject_one, self.open), self.photo, self.caption,
                      box(label("角色名"), self.name, self.save, self.exclude, gap=6),
                      box(label("名字最早可见"), self.visible_from, None), self.note, margin=10, gap=6)
        body = box(left, right)
        body.setStretch(0, 5)
        body.setStretch(1, 4)
        layout = box(names, filters, guide, body, vertical=True, gap=7)
        layout.setContentsMargins(14, 10, 14, 10)
        self.setLayout(layout)
        self.resize(QSize(1080, 670).boundedTo(self.screen().availableSize()))
        self.search()

    def refresh_roster(self):
        self.roster = roster.candidates(self.page.db, self.scope)
        self.roster_hint.setVisible(not self.roster)
        self.manage_names.setText(f"全部名单与编辑（{len(self.roster)}）")
        for i, action in enumerate(self.quick):
            action.setVisible(i < len(self.roster))
            if i < len(self.roster):
                name, count = self.roster[i]
                short = name if len(name) <= 6 else name[:5] + "…"
                action.setText((f"{short} · {count}" if count else short).replace("&", "&&"))
                action.setToolTip(f"{name} · 字幕提及 {count} 次。点击查找并填名，已有勾选时只填名。")
        current = self.name.currentText()
        self.name.clear()
        self.name.addItems(list(dict.fromkeys([n for n, _ in self.roster] + list(self.counts))))
        self.name.setCurrentIndex(-1)
        self.name.setCurrentText(current)

    def edit_roster(self):
        dialog = RosterDialog(self)
        if dialog.exec():
            self.choose_name(dialog.chosen)
        dialog.deleteLater()

    def choose_name(self, name):
        if self.page.scope != self.scope:
            return self.reject()
        if not self.checked() and not self.pending():
            self.gallery.setCurrentIndex(0)
            self.cue.setText(name if dict(self.roster).get(name) else "")
            self.mode()
        self.name.setCurrentText(name)
        self.note.setText("已填入角色名。核对金圈并勾选后，点确认才会保存标记。")

    def backfill(self):
        if not self.go.isEnabled() or self.page.scope != self.scope:
            return
        try:
            filters = self.page.time_filters()
            mid, episodes = filters.pop("mid"), filters.pop("episodes")
            rows = [r for r in self.page.db.execute(
                "SELECT id,title,ep FROM media WHERE title=? AND ep<=? ORDER BY ep,id",
                (self.scope.title, self.scope.episode))
                    if (mid is None or r["id"] == mid) and (not episodes or r["ep"] in episodes)]
            if not rows:
                return error(self, "当前范围内没有可选影片。")
            dlg = portrait_setup.Backfill(self, self.page.db, rows, scope=self.scope, filters=filters)
            dlg.exec()
            if dlg.updated and self.page.scope == self.scope:
                if self.checked() or self.pending():
                    self.status.setText("索引已更新。请先保存当前勾选，再点查找刷新。")
                else:
                    self.search()
            dlg.deleteLater()
        except Exception as exc:
            error(self, exc)

    def mode(self):
        name = self.gallery.currentData()
        if not name or not self.query or name != self.query["name"]:
            self.method.setCurrentIndex(self.method.findData("suggest"))
        self.method.setEnabled(bool(name))
        self.name.setCurrentText(name or "")
        self.search()

    def switch_search(self):
        if not self.query["name"]:
            self.gallery.setCurrentIndex(self.gallery.findData(self.guide_name))
            self.cue.clear()
            self.words.clear()
        self.method.setCurrentIndex(self.method.findData(None if self.query.get("suggest") else "suggest"))
        self.mode()

    def guidance(self, result):
        name = self.query["name"] or self.last_name or self.query["cue"]
        count = self.counts.get(name, 0)
        self.switch.setVisible(bool(count))
        if not count:
            self.progress.setToolTip("")
            self.progress.setText("先选 3–5 张不同外观的参考图")
            self.advice.setText("正脸、侧脸、换装各挑一张。左上角选已有角色，可优先核对难区分的画面。")
            return
        self.guide_name = name
        suggest = self.query.get("suggest")
        self.switch.setText("找相似图" if suggest else "优先补图")
        self.switch.setToolTip("切换查找方式" if self.query["name"] else "清空称呼和画面词，在当前集数和时段内补图")
        use = result.get("reference_use", {})
        head = use.get("head")
        groups = use.get("groups", head)
        short = name if len(name) <= 18 else name[:17] + "…"
        title = f"{short}  ·  已标 {count} 张"
        if head is not None:
            title += f"  ·  头部可用 {head} 张"
        if "groups" in use:
            title += f"  ·  外观约 {groups} 组"
        self.progress.setToolTip("按头部特征粗略合并非常相似的参考图。组数只提示重复程度，不能判定姿势或识别率。所有可用原图仍参与比对。")
        if head == 0:
            advice = "先标一张清晰的头部图。若只标到衣服，请检查金圈位置和角色索引。"
        elif use.get("check_angles"):
            advice = "有参考图和其余图片差别很大。先在「角色参考」核对是否混入了别人。"
        elif suggest and not self.items:
            advice = "当前范围内没有更多建议，可以先停。需要找已有外观时点「找相似图」。"
        elif groups is not None and groups < 3 and head >= 5:
            advice = "相似外观已经够了。若还有漏找，只补没见过的侧脸、遮挡或换装。"
        elif (groups if groups is not None else count) < 3:
            advice = "起步可选 3–5 张不同外观。试试侧脸、戴帽或换装，跳过重复正脸。"
        elif suggest and not any(row.get("gain") for row in self.items):
            advice = "这批暂未发现能多找其他记录的候选，可以先停。有明显不同的造型再补。"
        elif count >= 5:
            advice = "可以先停。若还有漏找，只补 1–2 张能确认的新角度或新造型。"
        else:
            advice = "已有起步参考。先试「找相似图」，漏掉哪种外观再补哪种，不必逐张确认。"
        self.progress.setText(title)
        self.advice.setText(advice)

    def search(self):
        if not self.go.isEnabled():
            return
        try:
            filters = self.page.time_filters()
        except ValueError as exc:
            error(self, exc)
            return
        name = self.gallery.currentData()
        cue = self.cue.text().strip() or None
        words = self.words.text().strip() or None
        params = {**filters, "name": name, "cue": cue, "exact_cue": not self.bilingual.isChecked(), "words": words}
        if name and (method := self.method.currentData()):
            params[method] = True
        if self.query != params:
            self.name.setCurrentText(name or "")
            self.last_name = None
        self.query = params
        self.batches.clear()
        self.continuous = bool(name or cue or words)
        self.back.setText("上一批" if self.continuous else "上一页")
        self.next.setText("跳过这批" if self.continuous else "下一页")
        self.note.setText("确认后沿用角色名。未勾选只在本轮跳过，点查找可重看。"
                          if self.continuous else "点击大图可调整金圈并勾选。没把握就留空，换页前请先保存。")
        self.load(0)

    def skip(self):
        if self.continuous:
            self.note.setText("已跳过这批，没有新增角色标记。点查找可重看。")
        self.turn(1)

    def turn(self, direction):
        if self.continuous:
            if direction > 0:
                self.batches.append({row["_candidate"] for row in self.items})
            else:
                self.batches.pop()
                self.note.setText("已返回上一批，按当前参考图重新排序。")
            self.load(0)
        else:
            self.load(self.offset + direction * PAGE)

    def load(self, offset):
        limit = PAGE
        if self.continuous and self.grid.isVisible():
            # A submission advances the whole batch, including any rows below the fold.
            tile = self.grid.gridSize()
            columns = max(1, self.grid.viewport().width() // tile.width())
            rows = max(1, (self.grid.viewport().height() - 24) // tile.height())
            limit = min(limit, rows * columns)
        self.grid.clear()
        self.items, self.pictures = [], []
        self.preview(-1)
        self.update_count()
        self.switch.setEnabled(False)
        self.back.setEnabled(False)
        self.next.setEnabled(False)
        self.status.clear()
        self.status.setToolTip("")
        params = {**self.query, "offset": offset, "limit": limit}
        if self.continuous:
            params["seen"] = frozenset().union(*self.batches)
        self.offset = offset
        self.status.setText("正在查找已保存的图片…")
        if params["name"]:
            self.progress.setText("正在比对角色参考图…")
            self.advice.setText("只使用当前观看范围内可见的标记。")
        else:
            self.guidance({})
        self.switch.hide()
        controls = (self.go, self.gallery, self.cue, self.bilingual, self.words, self.manage_names, *self.quick)
        for control in (*controls, self.method):
            control.setEnabled(False)
        home, scope = self.home, self.scope

        def ready():
            for control in controls:
                control.setEnabled(True)
            self.method.setEnabled(bool(params["name"]))
            self.status.clear()

        background(self, lambda: _page(home, scope, params), self.show_results, ready)

    def show_results(self, data):
        if self.page.scope != self.scope:
            self.reject()
            return
        result, self.pictures = data
        self.items = [dict(item) for item in result["items"]]
        for row, pictures in zip(self.items, self.pictures, strict=True):
            pix = QPixmap()
            if pictures:
                pix.loadFromData(pictures[1])
            icon = QIcon(pix)
            if pictures:
                icon.addPixmap(pix, QIcon.Selected)
            title = PRIORITIES.get(row.get("priority"), f'{row["episode"]} · {lib.stamp(row["at"])[:-4]}')
            if row.get("gain"):
                title += f'  +{row["gain"]}'
            entry = QListWidgetItem(icon, title)
            hint = row.get("reason") or HINTS.get(row["status"], "待确认")
            entry.setToolTip(f'第 {row["episode"]} 集 · {lib.stamp(row["at"])}\n{hint}')
            if pictures:
                entry.setCheckState(Qt.Unchecked)
            else:
                entry.setFlags(Qt.NoItemFlags)
                entry.setText("图片离线")
            self.grid.addItem(entry)
        if not self.continuous:
            self.back.setEnabled(self.offset > 0)
            self.next.setEnabled(result["next_offset"] is not None)
        self.grid.setCurrentRow(next((i for i, p in enumerate(self.pictures) if p), -1))
        text = f'索引覆盖 {result["indexed"]} / {result["frames"]} 张取样图'
        if not result["frames"]:
            text = "所选范围内没有可用取样图。"
        elif result["damaged"]:
            text += "。请点「补建角色索引」修复头部索引。身体和运动索引可按原选项运行 index-portraits 修复。"
        elif not result["indexed"]:
            text = "还没有外观索引。点上方「补建角色索引」即可用已有取样图建立。也可手动标角色。"
        elif result.get("references") == 0:
            text = "没有可用参考。请在清晰的头部内标记，并检查参考图是否已建立索引。"
        elif not self.items and self.batches:
            text = "本轮已看完。点「查找」重新查看跳过的候选，或换个称呼继续。"
        elif not self.items and self.query.get("suggest"):
            text = "当前条件下没有需要优先补的候选。"
        elif not self.items:
            text += "。没有匹配，可去掉检索词或换一张参考图。"
        elif not all(self.pictures):
            text += "。部分图片不可读，请检查资料盘。"
        else:
            text += "。候选图的身份均待确认。"
        if result.get("unresolved"):
            text += " 另有仅匹配画面词的记录，可在分镜搜索中按动作查找。"
        use = result.get("reference_use", {})
        if use.get("unused") or use.get("body_only") or use.get("check_angles"):
            text += (f' 参考图中，头部可用 {use["head"]} 张，仅身体 {use["body_only"]} 张，'
                     f'未匹配 {use["unused"]} 张。')
            if use.get("check_angles"):
                text += "有角度差别很大，可在「角色参考」核对位置。"
        if match := result.get("cue_match"):
            example = match["example"]
            text = f'同时查找「{match["term"]}」 · {match["pairs"]} 处双语字幕对应（悬停查看原文）\n' + text
            self.status.setToolTip(f'第 {example["episode"]} 集  ·  {lib.stamp(example["start"])}\n'
                                   f'{example["source"]}\n{example["target"]}')
        if self.continuous and self.items:
            text = f"第 {len(self.batches) + 1} 批  ·  " + text
        self.status.setText(text)
        self.guidance(result)
        self.update_count()

    def preview(self, i):
        self.photo.image = QPixmap()
        self.photo.point = None
        self.caption.clear()
        self.caption.setToolTip("")
        valid = 0 <= i < len(self.items) and bool(self.pictures[i])
        self.open.setEnabled(valid)
        self.reject_one.setEnabled(valid)
        self.reject_one.setVisible(bool(self.gallery.currentData()))
        self.reject_one.setText("取消排除" if valid and self.items[i].get("negative") else "排除这张")
        if valid:
            row = self.items[i]
            self.photo.image.loadFromData(self.pictures[i][0])
            self.photo.point = row["point"]
            hint = PRIORITIES.get(row.get("priority"), HINTS.get(row["status"], "待确认"))
            guide = row.get("reason") or ""
            if row.get("gain"):
                hint += f' · 预计可多查 {row["gain"]} 条'
            if row.get("adjusted"):
                hint = "已调整位置"
                guide = ""
            if row.get("negative"):
                hint = "待排除"
                guide = "保存时将排除金圈所指位置。重新勾选会改为确认。"
            if subtitle := row.get("subtitle"):
                source = "听写" if subtitle.get("source") == "asr" else "字幕"
                if term := subtitle.get("matched_term"):
                    source += f"「{term}」"
                text = subtitle["text"]
                guide += ("\n" if guide else "") + f"附近{source}可能指向画外  ·  " + (
                    text[:40] + "…" if len(text) > 40 else text)
                self.caption.setToolTip(f'{lib.stamp(subtitle["start"])}  {text}')
            if not guide:
                guide = "点击大图可调整金圈，确认或排除后才会保存。"
            self.caption.setText(f'第 {row["episode"]} 集  ·  {lib.stamp(row["at"])}  ·  {hint}\n{guide}')
        self.photo.redraw()

    def reposition(self, point):
        i = self.grid.currentRow()
        if not 0 <= i < len(self.items) or not self.pictures[i]:
            return
        self.items[i] = {**self.items[i], "point": point, "adjusted": True}
        self.items[i].pop("negative", None)
        self.items[i].pop("original_title", None)
        entry = self.grid.item(i)
        # The original face crop may belong to someone else after a new click.
        thumb = self.photo.image.scaled(self.grid.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        icon = QIcon(tagged(thumb, point))
        entry.setIcon(icon)
        row = self.items[i]
        entry.setText(f'{row["episode"]} · {lib.stamp(row["at"])[:-4]}')
        entry.setToolTip("已调整位置")
        entry.setCheckState(Qt.Checked)
        self.preview(i)

    def checked(self):
        return [i for i in range(self.grid.count()) if self.pictures[i] and
                self.grid.item(i).checkState() == Qt.Checked]

    def pending(self):
        return [i for i, row in enumerate(self.items) if row.get("negative")]

    def toggle_negative(self):
        i = self.grid.currentRow()
        if not 0 <= i < len(self.items) or not self.pictures[i]:
            return
        entry, row = self.grid.item(i), self.items[i]
        entry.setCheckState(Qt.Unchecked)
        if row.pop("negative", False):
            entry.setText(row.pop("original_title"))
        else:
            row.update(negative=True, original_title=entry.text())
            entry.setText("× 待排除")
        self.preview(i)
        self.update_count()

    def check_changed(self, entry):
        i = self.grid.row(entry)
        if entry.checkState() == Qt.Checked and 0 <= i < len(self.items):
            row = self.items[i]
            if row.pop("negative", False):
                entry.setText(row.pop("original_title"))
                if i == self.grid.currentRow():
                    self.preview(i)
        self.update_count()

    def update_count(self):
        n, rejected = len(self.checked()), len(self.pending())
        self.switch.setEnabled(self.go.isEnabled() and not (n or rejected))
        if self.continuous:
            self.back.setEnabled(bool(self.batches) and not (n or rejected))
            self.next.setEnabled(bool(self.items) and not (n or rejected))
        self.save.setEnabled(n + rejected > 0)
        self.exclude.setVisible(not rejected)
        self.exclude.setEnabled(n > 0 and not rejected)
        self.save.setText(f"确认 {n} · 排除 {rejected}…" if rejected else (f"确认 {n} 张" if n else "确认勾选"))
        if self.continuous and not rejected:
            self.save.setText(f"确认 {n} 张并继续" if n else "确认并继续")

    def confirm(self, *, exclude=False):
        checked, negatives = self.checked(), self.pending()
        if exclude:
            checked, negatives = [], checked
        if not checked and not negatives:
            return
        name = self.name.currentText().strip()
        if not name:
            self.name.setFocus()
            self.note.setText("请先填写角色名。")
            return
        saved = 0
        try:
            visible = self.visible_from.text().strip()
            user.visibility(self.scope, visible)
            if negatives:
                options = {"accepted": len(checked)} if checked else {}
                if not confirm_exclusion(self, name, len(negatives), **options):
                    return
            for i in checked + negatives:
                if self.page.scope != self.scope:
                    raise ValueError("观看范围已变化，请重新打开。")
                row = self.items[i]
                portraits.picture(self.page.db, self.scope, row)
                user.mark(self.page.db, self.scope, row["ref"], name, row["at"], *row["point"],
                          visible_from=visible, exclude=i in negatives)
                self.changed = True
                saved += 1
                if row.pop("negative", False):
                    self.grid.item(i).setText(row.pop("original_title"))
                self.grid.item(i).setCheckState(Qt.Unchecked)
                if i not in negatives and self.gallery.findData(name) < 0:
                    self.gallery.addItem("按角色查找 · " + name, name)
                    if self.name.findText(name) < 0:
                        self.name.addItem(name)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.preview(self.grid.currentRow())
            self.update_count()
            error(self, f"已保存 {saved} 张，其余未保存。{exc}")
            return
        if checked:
            self.last_name = name
            self.counts[name] = len(user.gallery(self.page.db, self.scope, name).get(name, ()))
        if self.continuous:
            self.name.setCurrentText(name)
            self.turn(1)
        else:
            self.name.setCurrentIndex(-1)
            self.search()
        self.note.setText(f"已确认 {len(checked)} 张，排除 {len(negatives)} 张。其余跳过。可在「角色参考」撤回。")

    def locate(self):
        if self.page.scope == self.scope and self.grid.currentRow() >= 0:
            self.jump = self.items[self.grid.currentRow()]
            self.accept()
