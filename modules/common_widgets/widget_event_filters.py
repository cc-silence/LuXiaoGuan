"""通过 QWidget 原生样式初始化给控件注册过滤器，避免拦截浏览器内部对象。"""
import sys
import weakref
from shiboken6 import isValid
from PySide6.QtWidgets import QStyle, QWidget
from .button_focus_style import ButtonFocusStyle


class WidgetFilterStyle(ButtonFocusStyle):
    """保留原平台样式；弱引用过滤器，只监听存活控件。"""
    def __init__(self, base):
        name = base.objectName()
        super().__init__(base)
        self.setObjectName(name)
        self.registrations = []

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        native = super().styleHint(hint, option, widget, returnData)
        if (sys.platform.startswith("linux")
                and hint == QStyle.SH_LineEdit_PasswordCharacter
                and widget is not None and widget.property("routerPasswordMask")):
            from .password_line_edit import password_mask_character
            return password_mask_character(widget.font(), native, sys.platform)
        return native

    def polish(self, target):
        result = super().polish(target)
        if isinstance(target, QWidget):
            for reference, accepts in tuple(self.registrations):
                event_filter = reference()
                if event_filter is None or not isValid(event_filter):
                    self.registrations.remove((reference, accepts))
                elif accepts(target):
                    target.installEventFilter(event_filter)
        return result


def ensure_widget_filter_style(app):
    """Create one native-style proxy for focus painting and widget policies."""
    style = getattr(app, '_winbox_widget_filter_style', None)
    if style is None or not isValid(style):
        registrations = getattr(style, "registrations", [])
        # Adopt the actual chain before setStyle: Qt then retains it as our child.
        # Recreating by objectName would discard same-name custom style behavior.
        style = WidgetFilterStyle(app.style())
        style.registrations = registrations
        app._winbox_widget_filter_style = style
        app.setStyle(style)
    return style


def install_widget_event_filter(app, event_filter, accepts):
    """注册现有和后建控件； accepts 决定监听范围，不轮询、不保存控件列表。"""
    style = ensure_widget_filter_style(app)
    if any(item[0]() is event_filter for item in style.registrations):
        return
    style.registrations.append((weakref.ref(event_filter), accepts))
    for widget in app.allWidgets():
        if accepts(widget):
            widget.installEventFilter(event_filter)
