# -*- coding: utf-8 -*-
from Components.Label import Label
from Screens.Screen import Screen
from enigma import eTimer


class PVRHintBar(Screen):
    # Note: In Enigma2 ARGB hex, 00 = opaque, ff = transparent
    skin = """
    <screen name="XStreamityPVR_HintBar" position="560,12" size="930,44" backgroundColor="#100b1324" flags="wfNoBorder" zPosition="10">
        <eLabel position="0,0" size="930,2" backgroundColor="#2ea043" zPosition="1" />
        <eLabel position="0,42" size="930,2" backgroundColor="#2ea043" zPosition="1" />
        <widget name="hint_text" position="12,4" size="906,36" font="Regular;21" foregroundColor="#f0f6fc" backgroundColor="#100b1324" halign="center" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self["hint_text"] = Label("")

    def setHint(self, text):
        try:
            self["hint_text"].setText(str(text or ""))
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