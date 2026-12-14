# -*- coding: utf-8 -*-
from Components.Label import Label
from Screens.Screen import Screen
from enigma import eTimer


class PVRHintBar(Screen):
    # Positioned cleanly at x=855..1870, y=986..1012:
    # - Right of vod_cover poster (x<=845) and pagination
    # - Below Director / Country values (y<=985)
    # - Directly above bottom color buttons (y>=1015)
    # Note: In Enigma2 ARGB hex, 00 = opaque, ff = transparent.
    skin = """
    <screen name="XStreamityPVR_HintBar" position="855,986" size="1015,26" backgroundColor="#100b1324" flags="wfNoBorder" zPosition="10">
        <widget name="bar_top_ok" position="0,0" size="1015,2" backgroundColor="#002ea043" zPosition="1" />
        <widget name="bar_bot_ok" position="0,24" size="1015,2" backgroundColor="#002ea043" zPosition="1" />
        <widget name="bar_top_flt" position="0,0" size="1015,2" backgroundColor="#00d29922" zPosition="1" />
        <widget name="bar_bot_flt" position="0,24" size="1015,2" backgroundColor="#00d29922" zPosition="1" />
        <widget name="hint_text" position="10,2" size="995,22" font="Regular;18" foregroundColor="#f0f6fc" backgroundColor="#100b1324" halign="center" valign="center" transparent="1" zPosition="2" />
        <widget name="hint_text_flt" position="10,2" size="995,22" font="Regular;18" foregroundColor="#ffd33d" backgroundColor="#100b1324" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self["bar_top_ok"] = Label("")
        self["bar_bot_ok"] = Label("")
        self["bar_top_flt"] = Label("")
        self["bar_bot_flt"] = Label("")
        self["hint_text"] = Label("")
        self["hint_text_flt"] = Label("")
        self._is_filter = False
        self.onLayoutFinish.append(self._onReady)

    def _onReady(self):
        self._applyStyle()

    def _applyStyle(self):
        try:
            if self._is_filter:
                self["bar_top_ok"].hide()
                self["bar_bot_ok"].hide()
                self["hint_text"].hide()
                self["bar_top_flt"].show()
                self["bar_bot_flt"].show()
                self["hint_text_flt"].show()
            else:
                self["bar_top_flt"].hide()
                self["bar_bot_flt"].hide()
                self["hint_text_flt"].hide()
                self["bar_top_ok"].show()
                self["bar_bot_ok"].show()
                self["hint_text"].show()
        except Exception:
            pass

    def setHint(self, text):
        txt = str(text or "")
        self._is_filter = txt.startswith("FILTER ACTIVE:")
        try:
            self["hint_text"].setText(txt)
            self["hint_text_flt"].setText(txt)
            self._applyStyle()
        except Exception:
            pass


def _get_hint_dialog(session):
    dlg = getattr(session, "_xstreamitypvr_hint_dlg", None)
    if dlg is None:
        dlg = session.instantiateDialog(PVRHintBar)
        session._xstreamitypvr_hint_dlg = dlg
    return dlg


def show_pvr_hint(session, text):
    try:
        dlg = _get_hint_dialog(session)
        dlg.setHint(text)
        dlg.show()
    except Exception as e:
        print("[XStreamityPVR][HintBar] show error:", e)


def hide_pvr_hint(session):
    try:
        dlg = getattr(session, "_xstreamitypvr_hint_dlg", None)
        if dlg is not None:
            dlg.hide()
    except Exception:
        pass


class ScreenHintWatcher:
    """Attach to VOD/Series/CatchUp/Live screens to show live contextual key hints."""

    def __init__(self, screen, text_provider):
        self.screen = screen
        self.session = screen.session
        self.text_provider = text_provider
        self._timer = eTimer()
        self._timer.callback.append(self._tick)
        self._last_text = None

        screen.onShow.append(self.start)
        screen.onHide.append(self.stop)
        screen.onClose.append(self.stop)

    def start(self):
        self._last_text = None
        self._tick()
        try:
            self._timer.start(700, False)
        except Exception:
            pass

    def stop(self):
        try:
            self._timer.stop()
        except Exception:
            pass
        hide_pvr_hint(self.session)

    def _tick(self):
        try:
            txt = self.text_provider()
            if txt != self._last_text:
                self._last_text = txt
                show_pvr_hint(self.session, txt)
        except Exception:
            pass