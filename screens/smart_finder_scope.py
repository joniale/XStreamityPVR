# -*- coding: utf-8 -*-
import os
import threading

import requests
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eTimer

from .. import xstreamity_globals as glob
from ..core.pvr_config import get_setting
from ..plugin import hdr


class _TreeNode:
    def __init__(self, node_id, name, node_type, data, depth=0, parent_id=None, expandable=False):
        self.id = str(node_id)
        self.name = str(name)
        self.node_type = node_type  # "all" | "category" | "bouquet" | "series" | "season"
        self.data = data
        self.depth = int(depth)
        self.parent_id = parent_id
        self.expandable = bool(expandable)
        self.expanded = False
        self.loaded = False
        self.children = []  # list of node_id
        self.selected = False


class SmartFinderScopeScreen(Screen):
    """
    Step 1: Hierarchical Indented Scope Selector.
    - Auto-loads Xtream categories on a background thread when opened directly from
      Main Menu (before menu.py populates playlist["data"]).
    - Supports nested Xtream categories (parent_id) when present.
    - Supports lazy expansion inside TV Series:
        Category -> Series (e.g. Dr. Who) -> Seasons (Season 1, Season 2, ...)
    - Exact tree selection semantics:
        * Selecting/deselecting a parent cascades to ALL its descendants.
        * Selecting/deselecting a child does NOT affect its siblings.
        * Partially selected parents show [-] (neither [ ] nor [X]).
    - Controls:
        OK: Toggle selection (with cascade)
        RIGHT / 6: Expand / Collapse folder (loads subfolders on demand in background)
        LEFT: Collapse folder (or jump to parent)
        YELLOW: Select / Clear All
        GREEN: Proceed to Filters
    """

    skin = """
    <screen name="XStreamityPVR_SmartFinderScope" position="0,0" size="1920,1080" backgroundColor="#000d1117" flags="wfNoBorder">
        <eLabel position="70,50" size="1780,980" backgroundColor="#00161b22" zPosition="0" />
        <eLabel position="70,50" size="1780,6" backgroundColor="#1f6feb" zPosition="1" />

        <widget name="title" position="110,75" size="1120,60" font="Regular;40" foregroundColor="#f0f6fc" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <widget name="mode_badge" position="1240,75" size="520,60" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />

        <widget name="subtitle" position="110,145" size="1700,45" font="Regular;24" foregroundColor="#8b949e" backgroundColor="#00161b22" transparent="1" zPosition="2" />
        <eLabel position="110,200" size="1700,2" backgroundColor="#0030363d" zPosition="2" />

        <widget name="items_list" position="110,220" size="1700,665" font="Regular;27" itemHeight="48" foregroundColor="#e6edf3" backgroundColor="#00161b22" zPosition="2" />

        <eLabel position="110,905" size="1700,2" backgroundColor="#0030363d" zPosition="2" />
        <widget name="key_red" position="110,930" size="300,55" font="Regular;28" foregroundColor="#ff7b72" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_green" position="430,930" size="460,55" font="Regular;28" foregroundColor="#3fb950" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_yellow" position="910,930" size="420,55" font="Regular;28" foregroundColor="#d29922" backgroundColor="#00161b22" valign="center" transparent="1" zPosition="2" />
        <widget name="key_blue" position="1350,930" size="410,55" font="Regular;28" foregroundColor="#58a6ff" backgroundColor="#00161b22" halign="right" valign="center" transparent="1" zPosition="2" />
    </screen>
    """

    def __init__(
        self,
        session,
        initial_mode="live",
        playlist=None,
        origin="xstreamity",
        lock_mode=False,
        initial_category_id=None,
    ):
        Screen.__init__(self, session)
        self.session = session
        self.mode = initial_mode  # "live" | "vod" | "series"
        self.origin = origin      # "openvix" | "xstreamity"
        self.lock_mode = bool(lock_mode)
        self.playlist = playlist or {}
        self.initial_category_id = str(initial_category_id) if initial_category_id is not None else ""

        self._nodes = {}      # node_id -> _TreeNode
        self._roots = []      # ordered top-level node_ids (excluding "all")
        self._all_node = None
        self._visible_ids = []

        self._loading = False
        self._loading_cats = False
        self._cancel_event = threading.Event()
        self._load_lock = threading.Lock()
        self._load_result = None
        self._poll_timer = eTimer()
        self._poll_timer.callback.append(self._pollAsyncResult)

        orig_lbl = "OpenViX Bouquets" if self.origin == "openvix" else "XStreamityPVR"
        self["title"] = Label("Smart Content Finder - Scope ({})".format(orig_lbl))
        self["mode_badge"] = Label("")
        expand_txt = "  |  RIGHT/6: Expand Subfolders  |  LEFT: Collapse" if self.mode == "series" else "  |  RIGHT/6: Expand  |  LEFT: Collapse"
        self["subtitle"] = Label(
            "OK: Mark/Unmark (cascades to children)" + expand_txt + "  |  GREEN: Filters"
        )
        self["items_list"] = MenuList([])

        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Next: Choose Filters")
        self["key_yellow"] = Label("Select / Clear All")
        self["key_blue"] = Label("" if self.lock_mode else "Mode: Live TV")

        self["actions"] = ActionMap(
            ["XStreamityActions", "NumberActions", "OkCancelActions", "ColorActions", "DirectionActions", "ChannelSelectBaseActions"],
            {
                "cancel": self.close,
                "red": self.close,
                "ok": self.toggleCurrent,
                "green": self.proceedNext,
                "yellow": self.toggleAll,
                "blue": self.cycleMode,
                "right": self.expandOrToggleCurrent,
                "6": self.expandOrToggleCurrent,
                "left": self.collapseOrParent,
                "up": lambda: self._move("moveUp"),
                "down": lambda: self._move("moveDown"),
                "channelUp": lambda: self._move("pageUp"),
                "channelDown": lambda: self._move("pageDown"),
            },
            -2,
        )

        self.onLayoutFinish.append(self._loadScopes)
        self.onClose.append(self._cleanup)

    def _cleanup(self):
        self._cancel_event.set()
        try:
            self._poll_timer.stop()
        except Exception:
            pass

    def _mode_badge_text(self):
        mode_lbls = {"live": "Live TV EPG", "vod": "VOD Movies", "series": "TV Series"}
        return "MODE: {}".format(mode_lbls.get(self.mode, "").upper())

    def _move(self, direction):
        ml = self["items_list"]
        if ml and ml.instance:
            ml.instance.moveSelection(getattr(ml.instance, direction))

    def cycleMode(self):
        if self.lock_mode or self._loading:
            return
        modes = ["live", "vod", "series"]
        idx = modes.index(self.mode) if self.mode in modes else 0
        self.mode = modes[(idx + 1) % len(modes)]
        self.initial_category_id = ""
        self._loadScopes()

    def _add_xtream_categories_tree(self, raw_cats, hidden_set, allow_series_expand=False):
        cat_nodes = {}
        parent_links = {}
        for c in (raw_cats or []):
            if not isinstance(c, dict):
                continue
            cid = str(c.get("category_id", "")).strip()
            cname = str(c.get("category_name", "")).strip()
            pid = str(c.get("parent_id", "0") or "0").strip()
            if not cid or not cname or cid in hidden_set:
                continue
            nid = "cat:" + cid
            cat_nodes[nid] = _TreeNode(
                nid,
                cname,
                "category",
                {"cat_id": cid},
                depth=0,
                parent_id=None,
                expandable=allow_series_expand,
            )
            if pid and pid != "0" and pid != cid:
                parent_links[nid] = "cat:" + pid

        # Attach real Xtream parent_id nesting when present
        for nid, node in cat_nodes.items():
            self._nodes[nid] = node
        for nid, p_nid in parent_links.items():
            if p_nid in self._nodes:
                parent = self._nodes[p_nid]
                child = self._nodes[nid]
                parent.children.append(nid)
                parent.expandable = True
                parent.loaded = True
                child.parent_id = p_nid
            else:
                self._roots.append(nid)
        for nid in cat_nodes:
            if self._nodes[nid].parent_id is None and nid not in self._roots:
                self._roots.append(nid)

        def _assign_depth(nid, depth):
            node = self._nodes[nid]
            node.depth = depth
            for cnid in node.children:
                _assign_depth(cnid, depth + 1)

        for rid in self._roots:
            _assign_depth(rid, 0)

    def _apply_initial_category_selection(self):
        if self.initial_category_id and self.initial_category_id not in ("", "0", "-1", "-2"):
            target_nid = "cat:" + self.initial_category_id
            if target_nid in self._nodes:
                self._set_subtree_selected(target_nid, True)

    def _focus_initial_category(self):
        if self.initial_category_id and ("cat:" + self.initial_category_id) in self._visible_ids:
            idx = self._visible_ids.index("cat:" + self.initial_category_id)
            self["items_list"].moveToIndex(idx)

    def _startCategoriesFetch(self, mode, cat_key, api_action, hidden_key):
        pi = self.playlist.get("playlist_info") or {}
        player_api = str(pi.get("player_api", "")).strip()
        if not player_api:
            self._loading = False
            self._loading_cats = False
            self["mode_badge"].setText(self._mode_badge_text())
            return

        self._loading = True
        self._loading_cats = True
        self["mode_badge"].setText("Loading folders...")

        def _worker():
            cats_data = []
            err = None
            try:
                r = requests.get(
                    "{}&action={}".format(player_api, api_action),
                    headers=hdr,
                    timeout=(8, 20),
                    verify=False,
                )
                r.raise_for_status()
                raw = r.json()
                r.close()
                if isinstance(raw, list):
                    cats_data = raw
            except Exception as e:
                err = str(e)

            if self._cancel_event.is_set():
                return
            with self._load_lock:
                self._load_result = ("init_cats", mode, cat_key, hidden_key, cats_data, err)

        threading.Thread(target=_worker, daemon=True).start()
        self._poll_timer.start(150, False)

    def _loadScopes(self):
        mode_lbls = {"live": "Live TV EPG", "vod": "VOD Movies", "series": "TV Series"}
        self["mode_badge"].setText(self._mode_badge_text())
        if not self.lock_mode:
            self["key_blue"].setText("Mode: {}".format(mode_lbls.get(self.mode, "")))

        self._nodes = {}
        self._roots = []
        self._loading_cats = False

        need_fetch = None
        if self.mode == "live" and self.origin == "openvix":
            self._all_node = _TreeNode("__all__", "[ ALL OPENVIX LIVE BOUQUETS ]", "all", {"all": "__all__"}, depth=0)
            from ..core.epg_gap_filler import EPGGapFiller
            gf = EPGGapFiller.get_instance()
            skip_adult = bool(get_setting("gapfill_skip_adult", True))
            for fp in gf._active_bouquet_paths():
                fname = os.path.basename(fp)
                if skip_adult and ("adult" in fname.lower() or "18+" in fname.lower()):
                    continue
                bname = fname.replace("userbouquet.", "").replace(".tv", "").replace("bouquetmakerxtream_live_", "").replace("_", " ")
                nid = "bq:" + fp
                self._nodes[nid] = _TreeNode(nid, bname, "bouquet", {"path": fp}, depth=0)
                self._roots.append(nid)

        elif self.mode == "live":
            self._all_node = _TreeNode("__all__", "[ ALL LIVE CATEGORIES (PLAYLIST) ]", "all", {"cat_id": "0"}, depth=0)
            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get("livehidden") or []))
            cats = (self.playlist.get("data") or {}).get("live_categories") or []
            if cats:
                self._add_xtream_categories_tree(cats, hidden, allow_series_expand=False)
            else:
                need_fetch = ("live", "live_categories", "get_live_categories", "livehidden")

        elif self.mode == "vod":
            self._all_node = _TreeNode("__all__", "[ ALL VOD MOVIES / ALL FOLDERS ]", "all", {"cat_id": "0"}, depth=0)
            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get("vodhidden") or []))
            cats = (self.playlist.get("data") or {}).get("vod_categories") or []
            if cats:
                self._add_xtream_categories_tree(cats, hidden, allow_series_expand=False)
            else:
                need_fetch = ("vod", "vod_categories", "get_vod_categories", "vodhidden")

        else:
            self._all_node = _TreeNode("__all__", "[ ALL TV SERIES / ALL FOLDERS ]", "all", {"cat_id": "0"}, depth=0)
            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get("serieshidden") or []))
            cats = (self.playlist.get("data") or {}).get("series_categories") or []
            if cats:
                self._add_xtream_categories_tree(cats, hidden, allow_series_expand=True)
            else:
                need_fetch = ("series", "series_categories", "get_series_categories", "serieshidden")

        self._nodes["__all__"] = self._all_node
        self._apply_initial_category_selection()

        if need_fetch is not None:
            self._startCategoriesFetch(*need_fetch)
            self.refreshList()
            return

        self.refreshList()
        self._focus_initial_category()

    # ------------------------------------------------------------------
    # Tree Selection Semantics (Parent -> All Children, Partial [-])
    # ------------------------------------------------------------------
    def _set_subtree_selected(self, node_id, state):
        node = self._nodes.get(node_id)
        if not node:
            return
        node.selected = bool(state)
        for cid in node.children:
            self._set_subtree_selected(cid, state)

    def _get_visual_state(self, node_id):
        """Return 'checked' | 'partial' | 'unchecked' for any node."""
        node = self._nodes.get(node_id)
        if not node:
            return "unchecked"
        if not node.children:
            return "checked" if node.selected else "unchecked"

        child_states = [self._get_visual_state(cid) for cid in node.children]
        if all(s == "checked" for s in child_states):
            return "checked"
        if any(s in ("checked", "partial") for s in child_states):
            return "partial"
        return "unchecked"

    def _sync_ancestors(self, node_id):
        node = self._nodes.get(node_id)
        if not node:
            return
        cur_pid = node.parent_id
        while cur_pid and cur_pid in self._nodes:
            parent = self._nodes[cur_pid]
            if parent.children:
                parent.selected = all(self._get_visual_state(cid) == "checked" for cid in parent.children)
            cur_pid = parent.parent_id

    # ------------------------------------------------------------------
    # Lazy Background Subfolder Expansion (Category -> Series -> Seasons)
    # ------------------------------------------------------------------
    def expandOrToggleCurrent(self):
        if self._loading:
            return
        sel = self["items_list"].getCurrent()
        if not sel or sel[1] == "__loading__":
            return
        nid = sel[1]
        node = self._nodes.get(nid)
        if not node or not node.expandable:
            return

        if node.expanded:
            node.expanded = False
            self.refreshList(keep_nid=nid)
            return

        if node.loaded:
            node.expanded = True
            self.refreshList(keep_nid=nid)
            return

        # Fetch children lazily on a background thread (0 video connections, 1 lightweight API call)
        self._startLazyExpand(node)

    def collapseOrParent(self):
        if self._loading:
            return
        sel = self["items_list"].getCurrent()
        if not sel or sel[1] == "__loading__":
            return
        nid = sel[1]
        node = self._nodes.get(nid)
        if not node:
            return
        if node.expanded:
            node.expanded = False
            self.refreshList(keep_nid=nid)
        elif node.parent_id and node.parent_id in self._visible_ids:
            self.refreshList(keep_nid=node.parent_id)

    def _startLazyExpand(self, node):
        pi = self.playlist.get("playlist_info") or {}
        player_api = str(pi.get("player_api", "")).strip()
        if not player_api:
            return

        self._loading = True
        self["mode_badge"].setText("Loading subfolders...")

        def _worker():
            children_data = []
            err = None
            try:
                if node.node_type == "category":
                    cid = node.data["cat_id"]
                    r = requests.get("{}&action=get_series&category_id={}".format(player_api, cid), headers=hdr, timeout=(8, 20), verify=False)
                    r.raise_for_status()
                    raw = r.json() or []
                    r.close()
                    pl_info = self.playlist.get("player_info") or {}
                    hidden_s = set(str(x) for x in (pl_info.get("seriestitleshidden") or []))
                    for s in raw:
                        if not isinstance(s, dict):
                            continue
                        sid = str(s.get("series_id", "")).strip()
                        sname = str(s.get("name", "")).strip()
                        if not sid or not sname or sname == "None" or sid in hidden_s:
                            continue
                        children_data.append({
                            "id": "ser:{}:{}".format(cid, sid),
                            "name": sname,
                            "type": "series",
                            "data": {"cat_id": cid, "series_id": sid, "name": sname},
                            "expandable": True,
                        })
                    children_data.sort(key=lambda x: x["name"].lower())
                elif node.node_type == "series":
                    sid = node.data["series_id"]
                    cid = node.data["cat_id"]
                    sname = node.data["name"]
                    r = requests.get("{}&action=get_series_info&series_id={}".format(player_api, sid), headers=hdr, timeout=(8, 20), verify=False)
                    r.raise_for_status()
                    data = r.json() or {}
                    r.close()
                    eps_dict = data.get("episodes") or {}
                    s_keys = sorted(eps_dict.keys(), key=lambda x: int(x) if str(x).isdigit() else 999)
                    for sk in s_keys:
                        ep_cnt = len(eps_dict.get(sk) or [])
                        children_data.append({
                            "id": "sea:{}:{}:{}".format(cid, sid, sk),
                            "name": "Season {} ({} eps)".format(sk, ep_cnt),
                            "type": "season",
                            "data": {"cat_id": cid, "series_id": sid, "series_name": sname, "season": str(sk)},
                            "expandable": False,
                        })
            except Exception as e:
                err = str(e)

            if self._cancel_event.is_set():
                return
            with self._load_lock:
                self._load_result = ("expand", node.id, children_data, err)

        threading.Thread(target=_worker, daemon=True).start()
        self._poll_timer.start(150, False)

    def _pollAsyncResult(self):
        with self._load_lock:
            res = self._load_result
            if res is None:
                return
            self._load_result = None

        try:
            self._poll_timer.stop()
        except Exception:
            pass
        self._loading = False
        self._loading_cats = False
        self["mode_badge"].setText(self._mode_badge_text())

        kind = res[0]
        if kind == "init_cats":
            _k, mode, cat_key, hidden_key, cats_data, err = res
            if mode != self.mode:
                return
            if err:
                self.refreshList()
                self.session.open(MessageBox, "Could not load folders from server:\n{}".format(err), MessageBox.TYPE_ERROR, timeout=5)
                return

            # Cache fetched categories into active playlist so subsequent visits are instant
            self.playlist.setdefault("data", {})[cat_key] = cats_data
            try:
                cur_pl = getattr(glob, "active_playlist", None) or {}
                pl_url = str((self.playlist.get("playlist_info") or {}).get("full_url", "") or "")
                cur_url = str((cur_pl.get("playlist_info") or {}).get("full_url", "") or "")
                if pl_url and cur_url == pl_url:
                    cur_pl.setdefault("data", {})[cat_key] = cats_data
            except Exception:
                pass

            pl_info = self.playlist.get("player_info") or {}
            hidden = set(str(x) for x in (pl_info.get(hidden_key) or []))
            self._add_xtream_categories_tree(cats_data, hidden, allow_series_expand=(mode == "series"))
            self._apply_initial_category_selection()
            self.refreshList()
            self._focus_initial_category()
            return

        _k, parent_nid, children_data, err = res
        if err:
            self.session.open(MessageBox, "Could not load subfolders:\n{}".format(err), MessageBox.TYPE_ERROR, timeout=5)
            return

        parent = self._nodes.get(parent_nid)
        if not parent:
            return
        parent.loaded = True
        parent.expanded = True
        if not children_data:
            parent.expandable = False
            self.refreshList(keep_nid=parent_nid)
            return

        inherit_selected = (self._get_visual_state(parent_nid) == "checked") or (self._all_node.selected)
        for ch in children_data:
            cnid = ch["id"]
            if cnid in self._nodes:
                continue
            node = _TreeNode(
                cnid,
                ch["name"],
                ch["type"],
                ch["data"],
                depth=parent.depth + 1,
                parent_id=parent_nid,
                expandable=ch["expandable"],
            )
            node.selected = inherit_selected
            self._nodes[cnid] = node
            parent.children.append(cnid)

        self.refreshList(keep_nid=parent_nid)

    # ------------------------------------------------------------------
    # Rendering & Actions
    # ------------------------------------------------------------------
    def _flatten_visible(self):
        out = ["__all__"]

        def _walk(nid):
            node = self._nodes.get(nid)
            if not node:
                return
            out.append(nid)
            if node.expanded and node.children:
                for cnid in node.children:
                    _walk(cnid)

        for rid in self._roots:
            _walk(rid)
        return out

    def refreshList(self, keep_nid=None):
        cur_sel = self["items_list"].getCurrent()
        target_nid = keep_nid if keep_nid is not None else (cur_sel[1] if cur_sel else "__all__")

        self._visible_ids = self._flatten_visible()
        rows = []
        for nid in self._visible_ids:
            node = self._nodes[nid]
            if nid == "__all__":
                mark = "[X]" if node.selected else "[ ]"
                rows.append(("{} {}".format(mark, node.name), nid))
                continue

            vstate = self._get_visual_state(nid)
            mark = "[X]" if vstate == "checked" else ("[-]" if vstate == "partial" else "[ ]")
            indent = ("    " * node.depth)
            branch = "└─ " if node.depth > 0 else ""
            if node.expandable:
                arrow = "[-] " if node.expanded else "[+] "
            else:
                arrow = ""
            rows.append(("{}{}{} {}{}".format(indent, branch, mark, arrow, node.name), nid))

        if self._loading_cats and not self._roots:
            rows.append(("    Loading folders from server (0 video connections)...", "__loading__"))

        self["items_list"].setList(rows)
        if target_nid in self._visible_ids:
            self["items_list"].moveToIndex(self._visible_ids.index(target_nid))
        elif rows:
            self["items_list"].moveToIndex(0)

    def toggleCurrent(self):
        if self._loading:
            return
        sel = self["items_list"].getCurrent()
        if not sel or sel[1] == "__loading__":
            return
        nid = sel[1]
        if nid == "__all__":
            new_st = not self._all_node.selected
            self._all_node.selected = new_st
            for rid in self._roots:
                self._set_subtree_selected(rid, False)
            self.refreshList(keep_nid=nid)
            return

        self._all_node.selected = False
        cur_state = self._get_visual_state(nid)
        # Clicking a partial or unchecked node checks its entire subtree; clicking a fully checked node unchecks it
        new_st = (cur_state != "checked")
        self._set_subtree_selected(nid, new_st)
        self._sync_ancestors(nid)
        self.refreshList(keep_nid=nid)

    def toggleAll(self):
        if self._loading:
            return
        all_checked = all(self._get_visual_state(rid) == "checked" for rid in self._roots) if self._roots else False
        self._all_node.selected = False
        target = not all_checked
        for rid in self._roots:
            self._set_subtree_selected(rid, target)
        self.refreshList()

    def _collect_minimal_scopes(self):
        """
        Walk the tree and emit the cleanest minimal scope list:
        - If a parent is fully checked, emit the parent (covers all its children!).
        - If a parent is partially checked, recurse into its children.
        """
        if self._all_node.selected:
            return [{"key": "__all__", "name": self._all_node.name, "data": self._all_node.data.get("all", "0"), "type": "all"}]

        chosen = []

        def _visit(nid):
            node = self._nodes.get(nid)
            if not node:
                return
            vstate = self._get_visual_state(nid)
            if vstate == "unchecked":
                return
            if vstate == "checked":
                if node.node_type == "bouquet":
                    chosen.append({"key": node.data["path"], "name": node.name, "data": node.data["path"], "type": "bouquet"})
                elif node.node_type == "category":
                    chosen.append({"key": node.data["cat_id"], "name": node.name, "data": node.data["cat_id"], "type": "category"})
                elif node.node_type == "series":
                    chosen.append({
                        "key": "ser:" + node.data["series_id"],
                        "name": node.name,
                        "data": node.data["cat_id"],
                        "series_id": node.data["series_id"],
                        "type": "series",
                    })
                elif node.node_type == "season":
                    chosen.append({
                        "key": "sea:{}:{}".format(node.data["series_id"], node.data["season"]),
                        "name": "{} - {}".format(node.data["series_name"], node.name),
                        "data": node.data["cat_id"],
                        "series_id": node.data["series_id"],
                        "season": node.data["season"],
                        "type": "season",
                    })
                return
            # Partial: inspect children individually
            for cnid in node.children:
                _visit(cnid)

        for rid in self._roots:
            _visit(rid)

        return chosen

    def proceedNext(self):
        if self._loading:
            return
        chosen_scopes = self._collect_minimal_scopes()
        if not chosen_scopes:
            chosen_scopes = [{"key": "__all__", "name": self._all_node.name, "data": self._all_node.data.get("all", "0"), "type": "all"}]

        from .smart_finder_filters import SmartFinderFilterScreen
        self.session.openWithCallback(
            self._onFiltersClosed,
            SmartFinderFilterScreen,
            self.mode,
            chosen_scopes,
            self.playlist,
            origin=self.origin,
            lock_mode=self.lock_mode,
        )

    def _onFiltersClosed(self, res=None):
        if isinstance(res, dict) and res.get("exit_all"):
            self.close(res)