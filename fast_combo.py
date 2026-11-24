"""频点下拉列表的性能优化。

不改动 pyside6-uic 生成的 ui_*.py：在 setupUi 之后把优化方法挂到已有的
qfluentwidgets ComboBox 实例上，保留原有外观、全部频点和交互方式。

优化点：
1. 限制菜单可见项数（15 项）；
2. 下拉菜单只构建一次并缓存，避免每次展开都逐项重建 QAction；
3. 批量建菜单时屏蔽 qfluentwidgets 的逐项 adjustSize()（原本是 O(N²)）；
4. findText 用字典索引，避免选中时的线性扫描；
5. 预暖菜单：文件加载后按帧分块构建，首次展开零等待；
6. 填充时共享 QIcon、屏蔽信号与重绘，避免多次构造字符串列表。
"""

from types import MethodType

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QAction, QIcon
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu, ComboItem
from qfluentwidgets.components.widgets.menu import (
    MenuAnimationManager,
    MenuAnimationType,
)

MAX_VISIBLE_ITEMS = 15
PREWARM_CHUNK = 400


class FastFreqComboBoxMixin:
    """挂到 ComboBox 实例上的优化方法（self 为 qfluentwidgets ComboBox）。"""

    # ---------- 条目 ----------

    def setItemsFast(self, labels):
        """一次性替换全部频点，索引 i 对应 labels[i]。"""
        was_blocked = self.blockSignals(True)
        self.setUpdatesEnabled(False)
        try:
            self._cancel_prewarm()
            self._invalidate_menu()
            self.items.clear()
            self._currentIndex = -1
            shared_icon = self._shared_icon
            self.items.extend(ComboItem(text, shared_icon) for text in labels)
            self._text_index = {text: i for i, text in enumerate(labels)}
            if labels:
                self._currentIndex = 0
                self.setText(labels[0])
        finally:
            self.setUpdatesEnabled(True)
            self.blockSignals(was_blocked)

    def findText(self, text):
        """O(1) 文本 -> 索引；频点文本唯一，字典映射无歧义。"""
        return self._text_index.get(text, -1)

    # ---------- 菜单构建 ----------

    def _create_menu(self):
        menu = ComboBoxMenu(self)
        view = menu.view
        menu._fast_originals = (view.adjustSize, menu.adjustSize, menu._hasItemIcon)
        # qfluentwidgets 每加一个 action 都会 adjustSize() 遍历已有全部项，
        # 这里临时屏蔽，构建结束后只统一算一次。
        view.adjustSize = lambda *args, **kwargs: None
        menu.adjustSize = lambda *args, **kwargs: None
        menu._hasItemIcon = lambda: False  # 频点项图标均为空，跳过全表扫描
        menu.setMaxVisibleItems(self.maxVisibleItems())
        return menu

    def _make_actions(self):
        actions = []
        for item in self.items:
            action = QAction(item.text)
            action.setEnabled(item.isEnabled)
            actions.append(action)
        return actions

    def _append_actions(self, menu, actions, start, end):
        for i in range(start, end):
            menu.addAction(actions[i])

    def _finalize_menu(self, menu):
        view_adjust, menu_adjust, has_icon = menu._fast_originals
        menu.view.adjustSize = view_adjust
        menu.adjustSize = menu_adjust
        menu._hasItemIcon = has_icon
        del menu._fast_originals
        view_adjust()  # 只做一次尺寸计算
        menu_adjust()

        # 展开时只按缓存宽度和可见项数算高度，不再逐项求 sizeHint()
        view = menu.view
        width = view.width()
        minimum_width = view.minimumWidth()
        margins = view.viewportMargins()

        def fast_adjust(pos=None, aniType=MenuAnimationType.NONE):
            _, available = MenuAnimationManager.make(view, aniType).availableViewSize(pos)
            height = min(
                available,
                view.itemsHeight() + margins.top() + margins.bottom() + 3,
            )
            view.setFixedSize(max(width, minimum_width), height)

        view.adjustSize = fast_adjust
        menu.view.itemClicked.connect(
            lambda item: self._onItemClicked(self.findText(item.text().lstrip()))
        )
        menu.closedSignal.connect(self._onDropMenuClosed)
        # 菜单要复用，关闭时不能被 Qt 删除
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        return menu

    def _build_menu_sync(self):
        menu = self._create_menu()
        actions = self._make_actions()
        self._append_actions(menu, actions, 0, len(actions))
        return self._finalize_menu(menu)

    def _showComboMenu(self):
        if not self.items:
            return
        menu = self._menu_cache
        if menu is None:
            if self._prewarm_timer is not None:
                # 预暖还没结束就被点击，立即完成后再展开
                self._finish_prewarm()
                menu = self._menu_cache
            else:
                menu = self._menu_cache = self._build_menu_sync()

        self.dropMenu = menu
        index = self.currentIndex()
        if 0 <= index < len(self.items):
            menu.setDefaultAction(menu.actions()[index])

        if menu.view.width() < self.width():
            menu.view.setMinimumWidth(self.width())
            menu.adjustSize()

        x = -menu.width() // 2 + menu.layout().contentsMargins().left() + self.width() // 2
        below = self.mapToGlobal(QPoint(x, self.height()))
        above = self.mapToGlobal(QPoint(x, 0))
        down = menu.view.heightForAnimation(below, MenuAnimationType.DROP_DOWN)
        up = menu.view.heightForAnimation(above, MenuAnimationType.PULL_UP)
        if down >= up:
            menu.view.adjustSize(below, MenuAnimationType.DROP_DOWN)
            menu.exec(below, aniType=MenuAnimationType.DROP_DOWN)
        else:
            menu.view.adjustSize(above, MenuAnimationType.PULL_UP)
            menu.exec(above, aniType=MenuAnimationType.PULL_UP)

    def _onDropMenuClosed(self):
        # dropMenu 表示“当前是否展开”，必须清空，否则下次点击会误判为需要关闭。
        # 复用的菜单对象由 _menu_cache 持有，不依赖 dropMenu。
        self.dropMenu = None

    # ---------- 预暖与缓存生命周期 ----------

    def prewarmMenu(self):
        """在事件循环空闲时分块构建菜单，避免首次展开卡顿。"""
        if (
            self._menu_cache is not None
            or self._prewarm_timer is not None
            or not self.items
        ):
            return
        menu = self._create_menu()
        self._prewarm_menu = menu
        self._prewarm_cursor = 0
        self._prewarm_enabled = self.isEnabled()
        self.setEnabled(False)
        timer = QTimer(self)
        timer.setInterval(0)
        timer.timeout.connect(self._prewarm_step)
        self._prewarm_timer = timer
        timer.start()

    def _prewarm_step(self):
        end = min(self._prewarm_cursor + PREWARM_CHUNK, len(self.items))
        for i in range(self._prewarm_cursor, end):
            item = self.items[i]
            action = QAction(item.text)
            action.setEnabled(item.isEnabled)
            self._prewarm_menu.addAction(action)
        self._prewarm_cursor = end
        if end >= len(self.items):
            self._finish_prewarm()

    def _finish_prewarm(self):
        timer = self._prewarm_timer
        if timer is not None:
            timer.stop()
            timer.deleteLater()
            self._prewarm_timer = None
        menu = self._prewarm_menu
        self._prewarm_menu = None
        if menu is not None:
            self._menu_cache = self._finalize_menu(menu)
        enabled = self._prewarm_enabled
        self._prewarm_enabled = None
        if enabled is not None:
            self.setEnabled(enabled)

    def _cancel_prewarm(self):
        timer = self._prewarm_timer
        if timer is not None:
            timer.stop()
            timer.deleteLater()
            self._prewarm_timer = None
        menu = self._prewarm_menu
        self._prewarm_menu = None
        if menu is not None:
            self._discard_menu(menu)
        enabled = self._prewarm_enabled
        self._prewarm_enabled = None
        if enabled is not None:
            self.setEnabled(enabled)

    def _discard_menu(self, menu):
        view_adjust, menu_adjust, has_icon = menu._fast_originals
        menu.view.adjustSize = view_adjust
        menu.adjustSize = menu_adjust
        menu._hasItemIcon = has_icon
        menu.close()
        menu.deleteLater()

    def _invalidate_menu(self):
        menu = self._menu_cache
        self._menu_cache = None
        self.dropMenu = None
        if menu is not None:
            menu.close()
            menu.deleteLater()


def install_fast_combobox(combo):
    """把优化方法挂到已有的 ComboBox 实例上（不改动生成的 UI 文件）。"""
    combo._text_index = {}
    combo._shared_icon = QIcon()
    combo._menu_cache = None
    combo._prewarm_timer = None
    combo._prewarm_menu = None
    combo._prewarm_cursor = 0
    combo._prewarm_enabled = None
    for name in (
        "setItemsFast",
        "findText",
        "prewarmMenu",
        "_create_menu",
        "_make_actions",
        "_append_actions",
        "_finalize_menu",
        "_build_menu_sync",
        "_showComboMenu",
        "_onDropMenuClosed",
        "_prewarm_step",
        "_finish_prewarm",
        "_cancel_prewarm",
        "_discard_menu",
        "_invalidate_menu",
    ):
        setattr(combo, name, MethodType(getattr(FastFreqComboBoxMixin, name), combo))
    combo.setMaxVisibleItems(MAX_VISIBLE_ITEMS)
