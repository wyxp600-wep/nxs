"""Render the desktop workbench from the same state and actions as MainWindow."""

from __future__ import annotations

import base64
from hashlib import sha256
import json
import re
import sys
import time
from sqlite3 import DatabaseError
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings, QWebEngineUrlRequestInterceptor
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication

from gui import runstore, theme
from gui.editor import INBOX
from nexus_core.dag_workflows import MODES, PRIMARY_MODES, ROLES, STATUS_LABELS


def _run_started(info):
    if not info or not info.active:
        return 0
    try:
        return datetime.strptime(info.run_id[:15], "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        return 0


def _retry_status(status):
    match = re.search(r"网络或限流重试 (\d+)/(\d+) · (\d+)s", status)
    if not match:
        return None
    attempt, total, remaining = map(int, match.groups())
    return {"attempt": attempt, "remaining": remaining, "duration": min(8, 2 ** min(attempt, 3)),
            "label": f"网络或限流重试 {attempt}/{total} · {remaining}s"}


class _WorkbenchRequests(QWebEngineUrlRequestInterceptor):
    """This page can load only its local UI and this session's tokenized previews."""

    def __init__(self, page, prefix_getter):
        super().__init__(page)
        self._prefix_getter = prefix_getter

    def interceptRequest(self, info):
        url = info.requestUrl()
        if url.scheme() in ("file", "qrc", "data", "blob", "about"):
            return
        prefix = self._prefix_getter()
        if (url.scheme() != "http" or not prefix or not url.toString().startswith(prefix)
                or bytes(info.requestMethod()) not in (b"GET", b"HEAD")):
            info.block(True)


class WorkbenchPage(QWebEnginePage):
    def __init__(self, url, parent, *, preview_prefix_getter=None):
        super().__init__(parent)
        self._url = url
        self._preview_prefix_getter = preview_prefix_getter

    def acceptNavigationRequest(self, url, _type, is_main_frame):
        if is_main_frame:
            return url == self._url
        raw = url.toString()
        if raw == "about:srcdoc" or url.scheme() in ("data", "blob"):
            return True
        if self._preview_prefix_getter is not None:
            prefix = self._preview_prefix_getter()
            if prefix and raw.startswith(prefix):
                return True
        return False

    def createWindow(self, _type):
        return None


class WebWorkbench(QWebEngineView):
    def __init__(self, window, *, demo=False):
        super().__init__(window)
        self._window = window
        url = QUrl.fromLocalFile(str(Path(__file__).resolve().parent / "web" / "index.html"))
        self._url = url
        self._bridge = WorkbenchBridge(window, self, demo)
        page = WorkbenchPage(url, self, preview_prefix_getter=self._bridge.preview_url_prefix)
        self.setPage(page)
        settings = page.settings()
        # Qt otherwise blocks file: -> loopback before the existing navigation whitelist runs.
        self._requests = _WorkbenchRequests(page, self._bridge.preview_url_prefix)
        page.setUrlRequestInterceptor(self._requests)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        for attribute in ("JavascriptCanOpenWindows",
                          "LocalStorageEnabled", "PluginsEnabled"):
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, attribute), False)
        self._channel = QWebChannel(page)
        self._channel.registerObject("workbench", self._bridge)
        page.setWebChannel(self._channel)
        self._timer = QTimer(self, interval=240)
        self._timer.timeout.connect(self._bridge.publish)
        self._coalesce = QTimer(self, interval=32, singleShot=True)
        self._coalesce.timeout.connect(self._bridge.publish)
        self._startup = QTimer(self, interval=8000, singleShot=True)
        self._startup.timeout.connect(self._fallback)
        self.loadFinished.connect(self._load_finished)
        page.renderProcessTerminated.connect(self._fallback)
        self.destroyed.connect(self._bridge.close_preview_server)

    def start(self):
        self._startup.start()
        self.setUrl(self._url)

    def activate(self):
        self._startup.stop()
        self._window.present_web_workbench(True)
        self._timer.start()

    def _load_finished(self, ok):
        if not ok:
            self._fallback()

    def request_palette(self, scope):
        self.setFocus()
        self._bridge.paletteRequested.emit(scope)

    def request_settings(self):
        self.setFocus()
        self._bridge.settingsRequested.emit()

    def publish_stream(self):
        if not self._coalesce.isActive():
            self._coalesce.start()

    def sync_poll_rate(self, active: bool):
        want = 220 if active else 900
        if self._timer.interval() != want:
            self._timer.setInterval(want)

    def _fallback(self, *_):
        self._startup.stop()
        self._timer.stop()
        self._window.present_web_workbench(False)
        print("nxs：新版界面加载失败，已打开原生工作台。", file=sys.stderr)


class WorkbenchBridge(QObject):
    updated = pyqtSignal(str)
    deltaUpdated = pyqtSignal(str)
    paletteRequested = pyqtSignal(str)
    settingsRequested = pyqtSignal()

    def __init__(self, window, web, demo):
        super().__init__(web)
        self.window = window
        self.web = web
        self.demo = demo
        self._last = ""
        self._rev = 0
        self._synced = False
        self._section_hashes: dict[str, str] = {}
        self._log_cursors: dict[str, int] = {}
        self._log_edges: dict[str, tuple[str, str]] = {}
        self._last_run_token: tuple[str, str] = ("", "")
        self._commands = []
        self._product_key = None
        self._product_summary = {}
        self._race_key = None
        self._race_cache = {}
        self._notes_cache_key = None
        self._notes_cache = []
        self._preview_server = None
        self._canvas_nodes_cache_key = None
        self._canvas_nodes_cache: dict[str, dict] = {}
        self._demo_canvas_node_states: dict[str, dict] = {}
        self._demo_title = "批量文件改名预览器"
        self._demo_html = {}
        self._demo_ref_images: dict[str, str] = {}
        self._demo_builds = [
            {"id": "demo-v2", "shortId": "v2 · 候选", "goal": "批量改名 + 重名拦截与撤销",
             "kind": "candidate", "stable": False, "confirmed": False,
             "x": 420, "y": 40, "parents": ["demo-v1"]},
            {"id": "demo-v1", "shortId": "v1 · 基线", "goal": "初始批量文件改名规则",
             "kind": "baseline", "stable": True, "confirmed": True,
             "x": 120, "y": 40, "parents": []},
        ]
        self._demo_counter = 2
        self._demo_cards = [
            {"id": "note-demo-1", "kind": "note", "title": "交互备忘",
             "body": "重名冲突时高亮红色并禁止误覆盖，保留一键撤销。", "x": 720, "y": 40, "image": ""},
        ]
        self._demo_decisions = {"demo-v1": "keep"}
        self._demo_seen = {"demo-v1"}
        self._demo_dead_ends = [
            {
                "id": "de-demo-1",
                "buildId": "demo-v2",
                "shortId": "demo-v2",
                "buildGoal": "批量改名 + 重名拦截与撤销",
                "body": "弹窗二次确认会打断批量高频操作，已放弃弹窗改为行内红色冲突徽章。",
                "createdAt": "2026-12-13T08:15:00+08:00",
            }
        ]
        self._demo_feedback = []
        self._editing_component = ""

    def _notes_file(self):
        return self.window.cwd / ".nexus" / "product" / "canvas_notes.json"

    def _load_real_notes(self):
        path = self._notes_file()
        try:
            st = path.stat()
            key = (str(path), st.st_mtime_ns, st.st_size)
            if key == self._notes_cache_key:
                return self._notes_cache
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._notes_cache_key = key
                self._notes_cache = data
                return data
        except (OSError, ValueError):
            self._notes_cache_key = None
            self._notes_cache = []
        return []

    def _save_real_notes(self, notes):
        path = self._notes_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
            self._notes_cache_key = None
        except OSError:
            pass

    def _race_groups(self, product, stamp):
        """Only finalized card results establish membership, never a goal, title or child run ID."""
        key = (product.root, stamp)
        if key == self._race_key:
            return self._race_cache
        groups = {}
        runs = product._local(product.root / ".nexus" / "runs")
        for path in runs.glob("*/dag/*/race-result.json"):
            try:
                if product._local(path).stat().st_size > 1024 * 1024:
                    continue
                result = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(result, dict) or result.get("card_id") != path.parent.name:
                    continue
                candidate = result.get("candidate_build")
                if isinstance(candidate, str) and candidate:
                    workflow = path.parents[2].name
                    groups[candidate] = sha256(workflow.encode()).hexdigest()[:12]
            except (OSError, ValueError):
                continue
        self._race_key, self._race_cache = key, groups
        return groups

    def product_summary(self):
        if self.demo:
            latest = self._demo_builds[0] if self._demo_builds else {"kind": "candidate"}
            stable = next((b["id"] for b in self._demo_builds if b.get("stable")), "demo-v1")
            return {
                "goal": self._demo_title,
                "count": len(self._demo_builds),
                "kind": latest["kind"],
                "stable": stable,
                "blueprint": 1,
                "builds": [
                    {**b, "decision": self._demo_decisions.get(b["id"], "")}
                    for b in self._demo_builds
                ],
                "cards": [dict(c) for c in self._demo_cards],
                "feedback": [dict(f) for f in self._demo_feedback],
                "protections": 1,
                "editingComponent": self._editing_component,
                "inboxSummary": self._demo_morning_inbox()["summary"],
            }
        from nexus_core.product import Product

        product = Product(self.window.cwd)
        try:
            if not product.db.is_file():
                self._product_key = None
                notes = self._load_real_notes()
                return {"cards": notes, "feedback": [], "protections": 0, "editingComponent": self._editing_component}
            stamp = product.db.stat()
            notes = self._load_real_notes()
            tasks = product.root / ".nexus" / "tasks"
            # The runner replaces TASK records atomically after publishing each result.
            task_stamp = tasks.stat().st_mtime_ns if tasks.is_dir() else 0
            key = (product.db, stamp.st_mtime_ns, stamp.st_size, len(notes), self._editing_component, task_stamp)
            if key != self._product_key:
                with product._connect() as conn:
                    if conn is None:
                        return {}
                    rows = conn.execute(
                        "SELECT id, file, goal, kind, confirmed_at, created_at, x, y "
                        "FROM build ORDER BY rowid DESC LIMIT 16"
                    ).fetchall()
                    total = conn.execute("SELECT count(*) FROM build").fetchone()[0]
                    stable_row = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
                    stable_id = stable_row["build"] if stable_row else ""
                    bp_row = conn.execute(
                        "SELECT revision FROM blueprint ORDER BY revision DESC LIMIT 1"
                    ).fetchone()
                    ancestry = {}
                    for edge in conn.execute("SELECT child, parent FROM ancestry"):
                        ancestry.setdefault(edge["child"], []).append(edge["parent"])
                    decisions = {}
                    for nrow in conn.execute(
                        "SELECT build, kind FROM note WHERE kind IN ('keep','reject','blend','dead_end') ORDER BY rowid"
                    ):
                        decisions[nrow["build"]] = nrow["kind"]
                    prot_count = conn.execute(
                        "SELECT count(*) FROM protection WHERE released_at IS NULL"
                    ).fetchone()[0]
                    fb_rows = []
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_queue'").fetchone():
                        fb_rows = [
                            dict(r) for r in conn.execute(
                                "SELECT id, build, kind, body FROM feedback_queue ORDER BY rowid LIMIT 40"
                            )
                        ]
                cards = list(notes)
                for ref in product.references():
                    cards.append({
                        "id": ref["id"], "kind": "reference", "title": ref["title"],
                        "body": "参考图素材", "x": int(ref["x"]), "y": int(ref["y"]),
                        "image": "", "imageRef": ref["id"], "imageHash": ref["file"],
                    })
                for pin in product.pins():
                    cards.append({
                        "id": pin["id"], "kind": "pin", "title": pin["title"],
                        "body": f"{pin['kind']} · {pin['build'][:8]}", "x": int(pin["x"]), "y": int(pin["y"]), "image": "",
                    })
                from nexus_core.bundles import is_bundle_filename
                race_groups = self._race_groups(product, (task_stamp, tuple(row["id"] for row in rows)))
                latest = rows[0] if rows else None
                inbox_summary = product.morning_inbox()["summary"]
                self._product_summary = (
                    {
                        "goal": " ".join(latest["goal"].split())[:120],
                        "count": total,
                        "kind": latest["kind"],
                        "stable": stable_id,
                        "blueprint": bp_row["revision"] if bp_row else 0,
                        "builds": [
                            {
                                "id": r["id"],
                                "shortId": r["id"][:8],
                                "goal": " ".join(r["goal"].split())[:52],
                                "kind": r["kind"],
                                "isBundle": bool(is_bundle_filename(r["file"])),
                                "raceGroup": race_groups.get(r["id"], ""),
                                "stable": r["id"] == stable_id,
                                "confirmed": bool(r["confirmed_at"]),
                                "decision": decisions.get(r["id"], ""),
                                "x": int(r["x"] or 0),
                                "y": int(r["y"] or 0),
                                "parents": ancestry.get(r["id"], []),
                            }
                            for r in rows
                        ],
                        "cards": cards,
                        "feedback": fb_rows,
                        "protections": prot_count,
                        "editingComponent": self._editing_component,
                        "inboxSummary": inbox_summary,
                    }
                    if latest
                    else {
                        "blueprint": bp_row["revision"] if bp_row else 0,
                        "builds": [], "cards": cards, "feedback": fb_rows,
                        "protections": prot_count, "editingComponent": self._editing_component,
                        "inboxSummary": inbox_summary,
                    }
                )
                self._product_key = key
            return self._product_summary
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return {"error": True}

    def _inject_editor(self, html, rel_path: str = "index.html"):
        try:
            from nexus_core.source_map_bridge import inject_source_anchors
            html, _ = inject_source_anchors(html, rel_path=rel_path)
        except Exception:
            pass
        bridge = """<script data-nxs-editor="1">(function(){
let editMode=false,recordMode=false,selected=null,hovered=null;
const box=document.createElement('div');
box.dataset.nxsOverlay='1';
box.style.cssText='position:fixed;pointer-events:none;z-index:2147483646;border:2px solid #4c58cc;background:rgba(76,88,204,.08);border-radius:4px;display:none;transition:all 60ms ease;';
const tag=document.createElement('span');
tag.style.cssText='position:absolute;top:-20px;left:-2px;padding:1px 6px;border-radius:4px;background:#4c58cc;color:#fff;font:600 10px/16px ui-monospace,monospace;white-space:nowrap;';
box.appendChild(tag);
const mount=()=>document.body&&!box.isConnected&&document.body.appendChild(box);
if(document.body)mount();else document.addEventListener('DOMContentLoaded',mount);
const toHex=c=>{const m=(c||'').match(/\\d+/g);if(!m||m.length<3)return '#ffffff';return '#'+m.slice(0,3).map(v=>(+v).toString(16).padStart(2,'0')).join('');};
const describe=el=>el.tagName.toLowerCase()+(el.id?'#'+el.id:'')+(typeof el.className==='string'&&el.className.trim()?'.'+el.className.trim().split(/\\s+/).slice(0,2).join('.'):'');
const recPath=el=>{if(!el||el.nodeType!==1)return '';if(el.id)return '#'+CSS.escape(el.id);const parts=[];let cur=el,d=0;while(cur&&cur.nodeType===1&&d<6){let s=cur.tagName.toLowerCase();const p=cur.parentElement;if(p){const sibs=Array.from(p.children).filter(c=>c.tagName===cur.tagName);if(sibs.length>1)s+=':nth-of-type('+(sibs.indexOf(cur)+1)+')';}parts.unshift(s);if(cur.id){parts[0]='#'+CSS.escape(cur.id);break;}cur=p;d++;}return parts.join('>');};
const findAnchor=el=>{const hit=el&&el.closest?el.closest('[data-nxs-src]'):null;return hit?hit.getAttribute('data-nxs-src')||'':'';};
const place=el=>{if(!el||el===document.body||el===document.documentElement||el.closest('[data-nxs-overlay]')){box.style.display='none';return;}const r=el.getBoundingClientRect();box.style.display='block';box.style.left=r.left+'px';box.style.top=r.top+'px';box.style.width=r.width+'px';box.style.height=r.height+'px';const anc=findAnchor(el);tag.textContent=anc?(describe(el)+' · '+anc):describe(el);};
const snapshot=()=>{const clone=document.documentElement.cloneNode(true);clone.querySelectorAll('[data-nxs-editor],[data-nxs-dev-bridge],[data-nxs-overlay]').forEach(n=>n.remove());clone.querySelectorAll('[data-nxs-src]').forEach(n=>n.removeAttribute('data-nxs-src'));return '<!doctype html>\\n'+clone.outerHTML;};
document.addEventListener('pointermove',e=>{if(!editMode&&!e.altKey)return;const el=document.elementFromPoint(e.clientX,e.clientY);if(el&&el!==hovered){hovered=el;place(el);}},true);
document.addEventListener('click',e=>{
  const el=document.elementFromPoint(e.clientX,e.clientY);
  if(!el||el===document.body||el===document.documentElement||el.closest('[data-nxs-overlay]'))return;
  if(recordMode&&!editMode){
    const txt=(el.innerText||el.value||'').trim().slice(0,36);
    window.parent.postMessage({type:'nxs-rec-event',op:'click',action:'点击',selector:describe(el),cssPath:recPath(el),tag:el.tagName.toLowerCase(),srcAnchor:findAnchor(el),summary:txt},'*');
  }
  if(!editMode&&!e.altKey)return;
  e.preventDefault();e.stopPropagation();selected=el;place(el);
  const cs=getComputedStyle(el);
  const directText=Array.from(el.childNodes).filter(n=>n.nodeType===3).map(n=>n.textContent).join('').trim()||el.innerText?.trim()||'';
  window.parent.postMessage({type:'nxs-el-select',tag:el.tagName.toLowerCase(),selector:describe(el),elementId:el.id||'',srcAnchor:el.getAttribute('data-nxs-src')||'',text:directText.slice(0,200),color:toHex(cs.color),bg:toHex(cs.backgroundColor),fontSize:parseInt(cs.fontSize,10)||14,radius:parseInt(cs.borderRadius,10)||0,padding:cs.padding||''},'*');
},true);
document.addEventListener('change',e=>{
  if(!recordMode||editMode)return;
  const el=e.target;if(!el||!el.tagName)return;
  const tag=el.tagName.toLowerCase(),it=(el.type||'').toLowerCase();
  const op=tag==='select'?'select':(it==='checkbox'||it==='radio')?(el.checked?'check':'uncheck'):'fill';
  const rawVal=String(el.value||'').slice(0,400);
  window.parent.postMessage({type:'nxs-rec-event',op,action:'输入',selector:describe(el),cssPath:recPath(el),tag,inputType:it,value:rawVal,checked:Boolean(el.checked),summary:rawVal.trim().slice(0,36)},'*');
},true);
window.addEventListener('message',e=>{const d=e.data||{};
if(d.type==='nxs-edit-mode'){editMode=Boolean(d.enabled);document.body.style.cursor=editMode?'crosshair':'';if(!editMode){box.style.display='none';selected=null;}}
else if(d.type==='nxs-record-mode'){recordMode=Boolean(d.enabled);}
else if(d.type==='nxs-el-patch'){let el=selected;if(!el&&d.srcAnchor){try{el=document.querySelector('[data-nxs-src="'+CSS.escape(d.srcAnchor)+'"]');}catch{}}if(!el&&d.elementId){el=document.getElementById(d.elementId);}if(el){if(d.styles&&typeof d.styles==='object'){for(const [k,v] of Object.entries(d.styles)){if(typeof v==='string')el.style.setProperty(k,v);}}if(typeof d.text==='string'&&el.children.length===0){el.textContent=d.text;}if(selected===el)place(el);window.parent.postMessage({type:'nxs-el-patched',applied:true},'*');}}
else if(d.type==='nxs-el-action'&&selected){if(d.action==='duplicate'){const copy=selected.cloneNode(true);selected.after(copy);selected=copy;place(selected);}else if(d.action==='delete'){selected.remove();selected=null;box.style.display='none';}window.parent.postMessage({type:'nxs-el-saved',html:snapshot()},'*');}});
})();</script>"""
        sync_bridge = """<script data-nxs-dev-bridge="compare-sync">(function(){
let syncOn=false,replaying=false,paneId='';
const cssPath=el=>{if(!el||el.nodeType!==1)return '';if(el.id)return '#'+CSS.escape(el.id);const parts=[];let cur=el,depth=0;while(cur&&cur.nodeType===1&&depth<6){let s=cur.tagName.toLowerCase();const parent=cur.parentElement;if(parent){const sibs=Array.from(parent.children).filter(c=>c.tagName===cur.tagName);if(sibs.length>1)s+=':nth-of-type('+(sibs.indexOf(cur)+1)+')';}parts.unshift(s);if(cur.id){parts[0]='#'+CSS.escape(cur.id);break;}cur=parent;depth++;}return parts.join('>');};
const send=payload=>{if(!syncOn||replaying)return;window.parent.postMessage({type:'nxs-sync-event',pane:paneId,...payload},'*');};
let scrollRaf=0;
window.addEventListener('scroll',()=>{if(!syncOn||replaying||scrollRaf)return;scrollRaf=requestAnimationFrame(()=>{scrollRaf=0;const maxX=Math.max(1,document.documentElement.scrollWidth-window.innerWidth);const maxY=Math.max(1,document.documentElement.scrollHeight-window.innerHeight);send({event:'scroll',scrollX:window.scrollX,scrollY:window.scrollY,rx:window.scrollX/maxX,ry:window.scrollY/maxY});});},{passive:true});
document.addEventListener('click',e=>{if(!syncOn||replaying||!e.isTrusted)return;const el=e.target&&e.target.nodeType===1?e.target:null;if(!el||el.closest('[data-nxs-overlay]'))return;send({event:'click',selector:cssPath(el),rx:e.clientX/Math.max(1,window.innerWidth),ry:e.clientY/Math.max(1,window.innerHeight)});},true);
const onField=e=>{if(!syncOn||replaying||!e.isTrusted)return;const el=e.target;if(!el||!el.tagName)return;send({event:e.type,selector:cssPath(el),value:typeof el.value==='string'?el.value.slice(0,2000):'',checked:Boolean(el.checked)});};
document.addEventListener('input',onField,true);
document.addEventListener('change',onField,true);
window.addEventListener('message',e=>{const d=e.data||{};
if(d.type==='nxs-sync-enable'){syncOn=Boolean(d.enabled);if(typeof d.pane==='string')paneId=d.pane;}
else if(d.type==='nxs-sync-theme'){document.documentElement.dataset.theme=d.dark?'dark':'light';document.documentElement.style.colorScheme=d.dark?'dark':'light';}
else if(d.type==='nxs-sync-replay'){replaying=true;try{
if(d.event==='scroll'){const maxX=Math.max(1,document.documentElement.scrollWidth-window.innerWidth);const maxY=Math.max(1,document.documentElement.scrollHeight-window.innerHeight);window.scrollTo(Math.round((d.rx||0)*maxX),Math.round((d.ry||0)*maxY));}
else if(d.event==='click'){let target=null;if(d.selector){try{target=document.querySelector(d.selector);}catch{}}if(!target&&typeof d.rx==='number'&&typeof d.ry==='number'){target=document.elementFromPoint(Math.round(d.rx*window.innerWidth),Math.round(d.ry*window.innerHeight));}if(target&&!target.closest('[data-nxs-overlay]'))target.click();}
else if((d.event==='input'||d.event==='change')&&d.selector){let target=null;try{target=document.querySelector(d.selector);}catch{}if(target){if(target.type==='checkbox'||target.type==='radio')target.checked=Boolean(d.checked);else if('value' in target)target.value=String(d.value||'');target.dispatchEvent(new Event(d.event,{bubbles:true}));}}
}finally{setTimeout(()=>{replaying=false;},30);}}});
})();</script>"""
        combined = bridge + sync_bridge
        if "</body>" in html:
            return html.replace("</body>", combined + "</body>", 1)
        return html + combined

    def _ensure_preview_server(self):
        from nexus_core.preview_server import PreviewServer

        srv = getattr(self, "_preview_server", None)
        if srv is None:
            srv = PreviewServer(self.window.cwd, inject_entry=self._inject_editor).start()
            self._preview_server = srv
        else:
            srv.set_root(self.window.cwd)
        return srv

    def preview_url_prefix(self) -> str:
        srv = getattr(self, "_preview_server", None)
        return srv.url_prefix if srv is not None else ""

    def close_preview_server(self) -> None:
        srv = getattr(self, "_preview_server", None)
        self._preview_server = None
        if srv is not None:
            srv.close()

    @pyqtSlot(str, result=str)
    def bundleManifest(self, build_id):
        """On demand only: no blobs, filesystem paths, tokens or source in the state stream."""
        from nexus_core.bundles import MAX_FILE_BYTES, guess_mime, normalize_rel_path
        from nexus_core.product import Product

        try:
            if self.demo:
                raise ValueError("演示版没有多文件清单")
            build = Product(self.window.cwd).get(build_id)
            if not build.is_bundle:
                raise ValueError("该版本不是多文件产物")
            manifest = build.candidate.load_manifest()
            files = []
            for rel, meta in sorted(manifest["files"].items()):
                rel = normalize_rel_path(rel)
                size = meta.get("size")
                if type(size) is not int or not 0 <= size <= MAX_FILE_BYTES:
                    raise ValueError("清单文件大小无效")
                files.append({"path": rel, "size": size, "mime": str(meta.get("mime") or guess_mime(rel))})
            return json.dumps({"ok": True, "entry": normalize_rel_path(manifest["entry"]), "files": files},
                              ensure_ascii=False)
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return json.dumps({"ok": False, "error": "无法读取多文件清单"}, ensure_ascii=False)

    @pyqtSlot(str, result=str)
    def interactivePreviewUrl(self, build_id):
        """Use an isolated document CSP for inline styles; retain the legacy data: fallback."""
        return self._preview_url(build_id, bundles_only=False)

    @pyqtSlot(str, result=str)
    def buildPreviewUrl(self, build_id):
        return self._preview_url(build_id, bundles_only=True)

    def _preview_url(self, build_id, *, bundles_only):
        """Return tokenized loopback URL for multi-file Bundle builds; empty string for single-file/demo."""
        if self.demo or not build_id:
            return ""
        from nexus_core.bundles import is_bundle
        from nexus_core.product import Product

        try:
            build = Product(self.window.cwd).get(build_id)
            if bundles_only and not is_bundle(build.candidate):
                return ""
            srv = self._ensure_preview_server()
            return srv.url_for(build.id, build.candidate.entry_path() if build.is_bundle else "index.html")
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return ""

    @pyqtSlot(str, result=str)
    def buildHtml(self, build_id):
        if self.demo:
            if build_id in self._demo_html:
                return self._inject_editor(self._demo_html[build_id])
            sample = Path(__file__).resolve().parent / "web" / "rename-preview.html"
            try:
                html = sample.read_text(encoding="utf-8")[:524_288]
            except OSError:
                return ""
            item = next((b for b in self._demo_builds if b["id"] == build_id), self._demo_builds[0] if self._demo_builds else {"id": "demo-v1", "shortId": "v1", "goal": ""})
            is_v1 = item["id"] == "demo-v1"
            raw_badge = "稳定基线 · v1" if is_v1 else f"{item['shortId']} · {item['goal']}"
            badge = (
                raw_badge.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            tint = "#0f8a5f" if is_v1 else "#3f4cc2"
            banner = (
                f'<div data-nxs-banner="1" style="display:flex;align-items:center;justify-content:space-between;'
                f'gap:10px;padding:8px 14px;background:{tint};color:#fff;'
                f'font:600 12px/1.4 system-ui,sans-serif;letter-spacing:.01em;">'
                f'<span>当前运行版本：{badge}</span>'
                f'<span style="opacity:.86;font-weight:500;">{"只读基线对照" if is_v1 else "交互式候选沙箱"}</span>'
                f'</div>'
            )
            if "<body>" in html:
                html = html.replace("<body>", "<body>" + banner, 1)
            else:
                html = banner + html
            return self._inject_editor(html)
        from nexus_core.product import Product

        try:
            build = Product(self.window.cwd).get(build_id)
            raw = build.candidate.read()[:524_288]
            return self._inject_editor(raw)
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return ""

    @pyqtSlot(str, str, result=str)
    def saveBuildHtml(self, build_id, html):
        """Derive an immutable kind='edit' child build instead of mutating content-addressed snapshots."""
        if not build_id or not html:
            return json.dumps({"ok": False, "error": "缺少构建编号或网页内容"}, ensure_ascii=False)
        from nexus_core.source_map_bridge import strip_dev_artifacts
        if len(html) > 524_288:
            return json.dumps({"ok": False, "error": "页面过大，未保存截断的版本"}, ensure_ascii=False)
        clean_html = strip_dev_artifacts(html)
        if self.demo:
            self._demo_html[build_id] = clean_html
            return json.dumps({"ok": True, "buildId": build_id, "immutable": False}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止保存修改"}, ensure_ascii=False)
        from nexus_core.bundles import is_bundle
        from nexus_core.product import Product

        try:
            product = Product(self.window.cwd)
            parent = product.get(build_id)
            goal = f"画布直接编辑 · {parent.goal[:40]}"
            if is_bundle(parent.candidate):
                entry = parent.candidate.entry_path()
                files = {rel: data for rel, data, _mime in parent.candidate.iter_files()}
                files[entry] = clean_html.encode("utf-8")
                derived = product.create_bundle(
                    files,
                    goal,
                    entry=entry,
                    kind="edit",
                    parents=(parent.id,),
                    revision=parent.blueprint_revision,
                    references=parent.references,
                )
            else:
                derived = product.create_build(
                    clean_html.encode("utf-8"),
                    goal,
                    kind="edit",
                    parents=(parent.id,),
                    revision=parent.blueprint_revision,
                    references=parent.references,
                )
            self._product_key = None
            self.publish()
            return json.dumps({"ok": True, "buildId": derived.id, "immutable": True}, ensure_ascii=False)
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(result=str)
    def tasteMemories(self):
        """Distill pending rules from shadow diffs and return all taste/pitfall memories."""
        if self.demo:
            return json.dumps({
                "ok": True,
                "added": 0,
                "entries": [
                    {
                        "id": "taste-demo-1",
                        "rule": "修改画布样式时保持亚光内容层与低对比细线分隔",
                        "trigger": "修改或审校 gui/web/workbench.css 时",
                        "files": ["gui/web/workbench.css"],
                        "status": "approved",
                        "source": "demo",
                    }
                ],
            }, ensure_ascii=False)
        from nexus_core import taste_memory

        try:
            res = taste_memory.distill_from_shadow(self.window.cwd)
            return json.dumps({
                "ok": True,
                "added": res["added"],
                "entries": res["entries"],
                "canManage": bool(self.window.cwd == self.window.engine_cwd),
            }, ensure_ascii=False)
        except (OSError, ValueError, DatabaseError, TypeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str, result=str)
    def setTasteMemoryStatus(self, memory_id, status):
        """Approve or disable a taste/pitfall memory entry."""
        if not memory_id:
            return json.dumps({"ok": False, "error": "缺少记忆编号"}, ensure_ascii=False)
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式不支持修改记忆库"}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止修改记忆库"}, ensure_ascii=False)
        from nexus_core import taste_memory

        try:
            entry = taste_memory.set_entry_status(self.window.cwd, memory_id, status)
            return json.dumps({
                "ok": True,
                "entry": entry,
                "entries": taste_memory.load_entries(self.window.cwd),
            }, ensure_ascii=False)
        except (OSError, KeyError, ValueError, DatabaseError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, result=str)
    def promoteTasteMemory(self, memory_id):
        """Promote an approved taste memory entry into .agents/skills/ and update .agents/INDEX.md."""
        if not memory_id:
            return json.dumps({"ok": False, "error": "缺少记忆编号"}, ensure_ascii=False)
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式不支持晋升技能"}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止晋升技能"}, ensure_ascii=False)
        from nexus_core import taste_memory

        try:
            res = taste_memory.promote_to_skill(self.window.cwd, memory_id)
            return json.dumps(res, ensure_ascii=False)
        except (OSError, KeyError, ValueError, DatabaseError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str, result=str)
    def compileRecordedTest(self, build_id, payload_json):
        """Compile recorded frontend events into a validated web_validation Playwright plan."""
        try:
            req = json.loads(payload_json or "{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return json.dumps({"ok": False, "error": "录制参数格式无效"}, ensure_ascii=False)

        from nexus_core.record_to_test import compile_recording_to_plan, save_recorded_plan

        try:
            events = req.get("events") if isinstance(req.get("events"), list) else []
            plan = compile_recording_to_plan(
                events,
                task=str(req.get("task") or ""),
                viewport=req.get("viewport") if isinstance(req.get("viewport"), dict) else None,
                repeats=int(req.get("repeats") or 1),
                assertion=req.get("assertion") if isinstance(req.get("assertion"), dict) else None,
            )
            plan_path = ""
            if not self.demo and self.window.cwd == self.window.engine_cwd and build_id:
                saved = save_recorded_plan(self.window.cwd, build_id, plan)
                try:
                    plan_path = saved.resolve().relative_to(self.window.cwd.resolve()).as_posix()
                except ValueError:
                    plan_path = str(saved)
            return json.dumps({
                "ok": True,
                "plan": plan,
                "planPath": plan_path,
                "actionsCount": len(plan["actions"]),
            }, ensure_ascii=False)
        except (OSError, ValueError, TypeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str, result=str)
    def runRecordedTest(self, build_id, payload_json):
        """Compile and run recorded interactions offline via web_validation.run."""
        if not build_id:
            return json.dumps({"ok": False, "error": "缺少构建编号"}, ensure_ascii=False)
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式不支持离线浏览器试跑"}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止运行验收试跑"}, ensure_ascii=False)
        try:
            req = json.loads(payload_json or "{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return json.dumps({"ok": False, "error": "录制参数格式无效"}, ensure_ascii=False)

        from nexus_core.record_to_test import compile_recording_to_plan, run_recorded_plan

        try:
            plan = req.get("plan") if isinstance(req.get("plan"), dict) else compile_recording_to_plan(
                req.get("events") if isinstance(req.get("events"), list) else [],
                task=str(req.get("task") or ""),
                viewport=req.get("viewport") if isinstance(req.get("viewport"), dict) else None,
                repeats=int(req.get("repeats") or 1),
                assertion=req.get("assertion") if isinstance(req.get("assertion"), dict) else None,
            )
            result = run_recorded_plan(self.window.cwd, build_id, plan)
            return json.dumps(result, ensure_ascii=False)
        except (OSError, ValueError, RuntimeError, DatabaseError, TypeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, result=str)
    def raceScorecard(self, build_id):
        """Return comparative automated scorecard for the race round containing build_id."""
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式暂无赛马评分卡"}, ensure_ascii=False)
        if not build_id:
            return json.dumps({"ok": False, "error": "缺少构建编号"}, ensure_ascii=False)
        from nexus_core.race_judge import load_or_evaluate_scorecard

        try:
            data = load_or_evaluate_scorecard(self.window.cwd, build_id)
            data["canMerge"] = bool(self.window.cwd == self.window.engine_cwd)
            return json.dumps(data, ensure_ascii=False)
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, result=str)
    def mergeRaceWinner(self, build_id):
        """One-click checkpointed 3-way merge of a race winner's patch into the workspace."""
        if not build_id:
            return json.dumps({"ok": False, "error": "缺少构建编号"}, ensure_ascii=False)
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式不支持合入主工作区"}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止合入主工作区"}, ensure_ascii=False)
        from nexus_core.race_judge import merge_race_winner

        try:
            res = merge_race_winner(self.window.cwd, build_id)
            self._product_key = None
            self._race_key = None
            self.publish()
            return json.dumps(res, ensure_ascii=False)
        except (OSError, PermissionError, RuntimeError, ValueError, DatabaseError, TypeError, AttributeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str, result=str)
    def previewSourceEdit(self, build_id, edit_json):
        """Compute 3-tier source edit resolution + Unified Diff preview without mutating snapshots."""
        return self._source_edit(build_id, edit_json, save=False)

    @pyqtSlot(str, str, result=str)
    def saveSourceEdit(self, build_id, edit_json):
        """Recompute against the same immutable parent, never the editor's live DOM."""
        return self._source_edit(build_id, edit_json, save=True)

    @pyqtSlot(str, str, result=str)
    def applySourceEditToWorkspace(self, build_id, edit_json):
        """Safely write a verified source edit back to the workspace with Guard + Checkpoint, then derive an immutable edit build."""
        if not build_id:
            return json.dumps({"ok": False, "error": "缺少构建编号"}, ensure_ascii=False)
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式不支持写回工作区源码"}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止写回工作区源码"}, ensure_ascii=False)
        try:
            req = json.loads(edit_json or "{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return json.dumps({"ok": False, "error": "编辑参数无效"}, ensure_ascii=False)

        from nexus_core.bundles import is_bundle
        from nexus_core.product import Product
        from nexus_core.source_map_bridge import apply_source_edit, apply_source_edit_to_workspace

        try:
            product = Product(self.window.cwd)
            build = product.get(build_id)
            bundle_flag = is_bundle(build.candidate)
            rel_path = build.candidate.entry_path() if bundle_flag else "index.html"
            raw_html = build.candidate.read()
            result = apply_source_edit(
                raw_html,
                src_anchor=str(req.get("srcAnchor") or ""),
                component_id=str(req.get("elementId") or req.get("component") or ""),
                text=req.get("text") if isinstance(req.get("text"), str) else None,
                styles=req.get("styles") if isinstance(req.get("styles"), dict) else None,
                rel_path=rel_path,
            )
            if not result["ok"] or not result["diff"]:
                raise ValueError(result.get("reason") or "未能定位变更，不能写回工作区")

            ws = apply_source_edit_to_workspace(
                self.window.cwd,
                raw_html,
                result["html"],
                rel_path=rel_path,
                is_bundle_build=bundle_flag,
                explicit_target=str(req.get("workspacePath") or ""),
            )
            saved = json.loads(self.saveBuildHtml(build_id, result["html"]))
            if not saved.get("ok"):
                return json.dumps(saved, ensure_ascii=False)
            return json.dumps({
                "ok": True,
                "buildId": saved["buildId"],
                "immutable": bool(saved.get("immutable", True)),
                "workspaceFile": ws["workspaceFile"],
                "checkpoint": ws["checkpoint"],
                "method": ws["method"],
                "tier": result["tier"],
                "anchor": result["anchor"],
            }, ensure_ascii=False)
        except (OSError, PermissionError, RuntimeError, ValueError, DatabaseError, TypeError, AttributeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    def _source_edit(self, build_id, edit_json, *, save):
        if not build_id:
            return json.dumps({"ok": False, "error": "缺少构建编号"}, ensure_ascii=False)
        try:
            req = json.loads(edit_json or "{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return json.dumps({"ok": False, "error": "编辑参数无效"}, ensure_ascii=False)
        from nexus_core.bundles import is_bundle
        from nexus_core.product import Product
        from nexus_core.source_map_bridge import apply_source_edit

        try:
            if self.demo:
                raw_html = self._demo_html.get(build_id) or ""
                if not raw_html:
                    sample = Path(__file__).resolve().parent / "web" / "rename-preview.html"
                    raw_html = sample.read_text(encoding="utf-8")[:524_288]
                rel_path = "index.html"
            else:
                product = Product(self.window.cwd)
                build = product.get(build_id)
                rel_path = build.candidate.entry_path() if is_bundle(build.candidate) else "index.html"
                raw_html = build.candidate.read()
            result = apply_source_edit(
                raw_html,
                src_anchor=str(req.get("srcAnchor") or ""),
                component_id=str(req.get("elementId") or req.get("component") or ""),
                text=req.get("text") if isinstance(req.get("text"), str) else None,
                styles=req.get("styles") if isinstance(req.get("styles"), dict) else None,
                rel_path=rel_path,
            )
            if save:
                if not result["ok"] or not result["diff"]:
                    raise ValueError("未能定位变更，不能派生新版")
                return self.saveBuildHtml(build_id, result["html"])
            if (result["tier"] == "visual_annotation" and not self.demo
                    and self.window.cwd == self.window.engine_cwd and req.get("fallbackToFeedback", True)):
                selector = str(req.get("selector") or req.get("srcAnchor") or "未知元素")
                changes = {k: req[k] for k in ("text", "styles") if k in req}
                note = f"[视觉批注降级] {selector[:240]}：{result['reason']}。期望修改：{json.dumps(changes, ensure_ascii=False)[:2000]}"
                if not any(item["body"] == note for item in product.queued_feedback(build_id)):
                    product.stage_feedback(build_id, "feedback", note)
                    self._product_key = None
                    self.publish()
                result["queued"] = True
            return json.dumps(
                {k: v for k, v in result.items() if k != "html"},
                ensure_ascii=False,
            )
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str)
    def renameBuild(self, build_id, goal):
        clean = " ".join(goal.split())[:80]
        if not build_id or not clean:
            return
        if self.demo:
            for item in self._demo_builds:
                if item["id"] == build_id:
                    item["goal"] = clean
                    break
            self.publish()
            return
        if self.window.cwd != self.window.engine_cwd:
            return
        from nexus_core.product import Product

        try:
            with Product(self.window.cwd)._connect() as conn:
                if conn is not None:
                    conn.execute("UPDATE build SET goal=? WHERE id=?", (clean, build_id))
                    conn.commit()
            self._product_key = None
            self.publish()
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            pass

    @pyqtSlot(str)
    def startResize(self, edges):
        if hasattr(self.window, "start_resize"):
            self.window.start_resize(edges or "")

    @pyqtSlot(str)
    def renameProduct(self, title):
        clean = " ".join(title.split())[:120]
        if not clean:
            return
        if self.demo:
            self._demo_title = clean
            self.publish()
            return
        if self._product_summary and self._product_summary.get("builds"):
            self.renameBuild(self._product_summary["builds"][0]["id"], clean)

    @pyqtSlot(str)
    def deleteDemoBuild(self, build_id):
        if not self.demo or len(self._demo_builds) <= 1:
            return
        self._demo_builds = [b for b in self._demo_builds if b["id"] != build_id]
        self._demo_html.pop(build_id, None)
        self.publish()

    @pyqtSlot(str, int, int)
    def moveBuild(self, build_id, x, y):
        if self.demo:
            for item in self._demo_builds:
                if item["id"] == build_id:
                    item["x"] = int(x)
                    item["y"] = int(y)
                    break
            return
        if self.window.cwd != self.window.engine_cwd:
            return
        from nexus_core.product import Product

        try:
            Product(self.window.cwd).move(build_id, int(x), int(y))
            self._product_key = None
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            pass

    @pyqtSlot(str, str, int, int, result=str)
    def addCanvasNote(self, title, body, x, y):
        from uuid import uuid4
        item = {
            "id": "note-" + uuid4().hex[:8],
            "kind": "note",
            "title": (" ".join(title.split()) or "画布便签")[:60],
            "body": body.strip()[:600] or "双击编辑这条便签或需求备忘…",
            "x": int(x),
            "y": int(y),
            "image": "",
        }
        if self.demo:
            self._demo_cards.append(item)
            self.publish()
            return item["id"]
        notes = self._load_real_notes()
        notes.append(item)
        self._save_real_notes(notes)
        self._product_key = None
        self.publish()
        return item["id"]

    @pyqtSlot(str, str, str)
    def updateCanvasNote(self, card_id, title, body):
        clean_title = (" ".join(title.split()) or "画布便签")[:60]
        clean_body = body.strip()[:600]
        if self.demo:
            for item in self._demo_cards:
                if item["id"] == card_id:
                    item["title"] = clean_title
                    item["body"] = clean_body
                    break
            self.publish()
            return
        notes = self._load_real_notes()
        for item in notes:
            if item.get("id") == card_id:
                item["title"] = clean_title
                item["body"] = clean_body
                break
        self._save_real_notes(notes)
        self._product_key = None
        self.publish()

    @pyqtSlot(str, str, int, int)
    def moveCanvasCard(self, card_id, kind, x, y):
        if self.demo:
            for item in self._demo_cards:
                if item["id"] == card_id:
                    item["x"] = int(x)
                    item["y"] = int(y)
                    break
            return
        if kind == "note":
            notes = self._load_real_notes()
            for item in notes:
                if item.get("id") == card_id:
                    item["x"] = int(x)
                    item["y"] = int(y)
                    break
            self._save_real_notes(notes)
            self._product_key = None
            return
        from nexus_core.product import Product
        try:
            product = Product(self.window.cwd)
            if kind == "reference":
                product.move_reference(card_id, int(x), int(y))
            elif kind == "pin":
                product.move_pin(card_id, int(x), int(y))
            self._product_key = None
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            pass

    @pyqtSlot(str, result=str)
    def referenceAssetData(self, asset_id):
        """按需拉取参考图 Data URI，避免在高频状态包中重复序列化大图片。"""
        clean_id = (asset_id or "").strip()
        if not clean_id:
            return ""
        if self.demo:
            return self._demo_ref_images.get(clean_id, "")
        from nexus_core.product import Product

        try:
            for ref in Product(self.window.cwd).references():
                if ref.get("id") != clean_id:
                    continue
                path = ref.get("path")
                if path is not None and path.is_file() and path.stat().st_size <= 4 * 1024 * 1024:
                    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
                return ""
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return ""
        return ""

    @pyqtSlot(str, str)
    def deleteCanvasCard(self, card_id, kind):
        if self.demo:
            self._demo_cards = [c for c in self._demo_cards if c["id"] != card_id]
            self._demo_ref_images.pop(card_id, None)
            self.publish()
            return
        if kind == "note":
            notes = [c for c in self._load_real_notes() if c.get("id") != card_id]
            self._save_real_notes(notes)
            self._product_key = None
            self.publish()
            return
        if kind == "pin":
            from nexus_core.product import Product
            try:
                Product(self.window.cwd).unpin(card_id)
                self._product_key = None
                self.publish()
            except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
                pass

    @pyqtSlot(result=str)
    def addReferenceImage(self):
        from uuid import uuid4
        if self.demo:
            svg = (
                "<svg xmlns='http://www.w3.org/2000/svg' width='220' height='110'>"
                "<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
                "<stop offset='0%' stop-color='#4c58cc'/><stop offset='100%' stop-color='#0f8a5f'/>"
                "</linearGradient></defs>"
                "<rect width='220' height='110' rx='10' fill='url(#g)'/>"
                "<rect x='14' y='16' width='90' height='14' rx='7' fill='rgba(255,255,255,0.88)'/>"
                "<rect x='14' y='40' width='192' height='54' rx='8' fill='rgba(255,255,255,0.18)'/>"
                "</svg>"
            )
            uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")
            card_id = "ref-" + uuid4().hex[:8]
            self._demo_ref_images[card_id] = uri
            card = {
                "id": card_id,
                "kind": "reference",
                "title": f"参考视觉 #{len(self._demo_cards) + 1}",
                "body": "风格与布局参考图（可框选参与融合）",
                "x": 720,
                "y": 180 + (len(self._demo_cards) % 3) * 150,
                "image": "",
                "imageRef": card_id,
                "imageHash": sha256(uri.encode("utf-8")).hexdigest()[:16],
            }
            self._demo_cards.append(card)
            self.publish()
            return card["id"]
        from PyQt6.QtWidgets import QFileDialog
        from nexus_core.product import Product
        path, _ = QFileDialog.getOpenFileName(self.window, "选择参考图片 (PNG)", str(self.window.cwd), "PNG 图片 (*.png)")
        if not path:
            return ""
        try:
            file_path = Path(path)
            asset_id = Product(self.window.cwd).add_reference(file_path.read_bytes(), file_path.stem)
            self._product_key = None
            self.publish()
            return asset_id
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return ""

    def _demo_morning_inbox(self) -> dict:
        stable_id = next((b["id"] for b in self._demo_builds if b.get("stable")), "demo-v1")
        unseen = []
        pending = []
        for b in self._demo_builds:
            bid = b["id"]
            if b.get("confirmed"):
                continue
            dec = self._demo_decisions.get(bid, "")
            is_unseen = bid not in self._demo_seen
            item = {
                "id": bid,
                "shortId": b.get("shortId") or bid[:8],
                "goal": b.get("goal") or "",
                "kind": b.get("kind") or "candidate",
                "createdAt": "2026-12-13T08:30:00+08:00",
                "x": int(b.get("x") or 0),
                "y": int(b.get("y") or 0),
                "parents": list(b.get("parents") or []),
                "gates": {"hard": "pass", "experience": "pass", "quality": "pass", "improvement": "pass"},
                "audit": {"outcome": "pass", "current": True, "reason": "50 轮改名与撤销通过", "at": "2026-12-13T08:28:00+08:00"},
                "perf": {"start_ms": 142.0, "max_frame_ms": 14.2, "max_heap_mb": 18.5, "max_feedback_ms": 22.0},
                "perfDelta": {"start_ms": -18.0, "max_frame_ms": -1.4, "max_heap_mb": -1.2, "max_feedback_ms": -4.0},
                "decision": dec,
                "deliverable": True,
            }
            if is_unseen:
                unseen.append(item)
            if dec not in ("keep", "reject", "dead_end"):
                pending.append({
                    "kind": "candidate",
                    "buildId": bid,
                    "shortId": item["shortId"],
                    "title": item["goal"],
                    "detail": "待拍板（四层通过，可对比试用 / 采纳定稿 / 融合 / 驳回）",
                    "decision": dec,
                    "x": item["x"],
                    "y": item["y"],
                })
        return {
            "stableId": stable_id,
            "unseenBuilds": unseen,
            "deadEnds": list(self._demo_dead_ends),
            "pendingDecisions": pending,
            "summary": {
                "unseen": len(unseen),
                "deadEnds": len(self._demo_dead_ends),
                "pending": len(pending),
            },
        }

    @pyqtSlot(result=str)
    def morningInbox(self):
        """Return aggregated morning decision inbox (unseen candidates, dead ends, pending decisions)."""
        if self.demo:
            return json.dumps(self._demo_morning_inbox(), ensure_ascii=False)
        from nexus_core.product import Product
        try:
            return json.dumps(Product(self.window.cwd).morning_inbox(), ensure_ascii=False)
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return json.dumps({
                "stableId": "", "unseenBuilds": [], "deadEnds": [], "pendingDecisions": [],
                "summary": {"unseen": 0, "deadEnds": 0, "pending": 0},
            }, ensure_ascii=False)

    @pyqtSlot(str, result=bool)
    def markBuildSeen(self, build_id):
        clean = (build_id or "").strip()
        if not clean:
            return False
        if self.demo:
            if clean == "*":
                self._demo_seen.update(b["id"] for b in self._demo_builds)
            else:
                self._demo_seen.update(part.strip() for part in clean.split(",") if part.strip())
            self.publish()
            return True
        from nexus_core.product import Product
        try:
            product = Product(self.window.cwd)
            if clean == "*":
                ids = [item["id"] for item in product.morning_inbox()["unseenBuilds"]]
            else:
                ids = [part.strip() for part in clean.split(",") if part.strip()]
            if ids:
                product.mark_seen(ids)
                self._product_key = None
                self.publish()
            return True
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return False

    @pyqtSlot(str, str, str, result=str)
    def resolveBuildDecision(self, build_id, decision, note=""):
        """Handle morning-inbox / compare-workbench one-click decisions."""
        bid = (build_id or "").strip()
        dec = (decision or "").strip().lower()
        clean_note = " ".join((note or "").split())[:400]
        if not bid or dec not in ("adopt_stable", "keep", "reject", "blend_with_stable"):
            return json.dumps({"ok": False, "error": "无效的构建编号或决策动作"}, ensure_ascii=False)

        if self.demo:
            self._demo_seen.add(bid)
            if dec == "adopt_stable":
                for b in self._demo_builds:
                    is_target = b["id"] == bid
                    b["stable"] = is_target
                    if is_target:
                        b["confirmed"] = True
                self._demo_decisions[bid] = "keep"
                self.window.status_left.setText(f"已采纳并定稿为新稳定版：{bid}")
                self.publish()
                return json.dumps({"ok": True, "adopted": True, "decision": dec, "detail": f"已将 {bid} 定稿为稳定基线"}, ensure_ascii=False)
            mapped = {"keep": "keep", "reject": "reject", "blend_with_stable": "blend"}[dec]
            self._demo_decisions[bid] = mapped
            self.publish()
            stable_id = next((b["id"] for b in self._demo_builds if b.get("stable")), "demo-v1")
            prompt = (
                f"对比稳定基线（{stable_id}）与候选版本（{bid}），融合两者最顺手的交互与视觉细节生成新候选版本。"
                + (f" 补充要求：{clean_note}" if clean_note else "")
                if dec == "blend_with_stable" else ""
            )
            return json.dumps({"ok": True, "adopted": False, "decision": dec, "prompt": prompt, "detail": "已记录版本决策"}, ensure_ascii=False)

        from nexus_core.product import Product
        product = Product(self.window.cwd)
        try:
            product.mark_seen([bid])
            stable_id = product.stable_id()
            if dec == "adopt_stable":
                try:
                    product.confirm(bid, expected_stable=stable_id)
                    self._product_key = None
                    self.window.status_left.setText(f"已通过四层门禁并定稿为新稳定版：{bid[:8]}")
                    self.publish()
                    return json.dumps({
                        "ok": True,
                        "adopted": True,
                        "decision": dec,
                        "detail": f"已定稿为新稳定基线（{bid[:8]}）",
                    }, ensure_ascii=False)
                except ValueError as exc:
                    product.add_note(bid, "keep", clean_note or f"标记保留候选（暂未定稿：{exc}）")
                    self._product_key = None
                    self.publish()
                    return json.dumps({
                        "ok": False,
                        "adopted": False,
                        "decision": "keep",
                        "error": str(exc),
                        "detail": f"未满足定稿硬门禁：{exc}（已标记为保留候选）",
                    }, ensure_ascii=False)

            note_kind = {"keep": "keep", "reject": "reject", "blend_with_stable": "blend"}[dec]
            default_body = {
                "keep": "晨间复核确认保留",
                "reject": "晨间复核驳回此候选",
                "blend_with_stable": "标记与当前稳定版融合",
            }[dec]
            product.add_note(bid, note_kind, clean_note or default_body)
            self._product_key = None
            self.window.status_left.setText(f"已处理候选决策（{note_kind}）：{bid[:8]}")
            self.publish()
            prompt = ""
            if dec == "blend_with_stable":
                base_label = stable_id or "当前基线"
                prompt = (
                    f"对比稳定基线（{base_label}）与候选版本（{bid}），融合两者最顺手的交互与视觉细节生成新候选版本。"
                    + (f" 补充要求：{clean_note}" if clean_note else "")
                )
            return json.dumps({
                "ok": True,
                "adopted": False,
                "decision": dec,
                "prompt": prompt,
                "detail": f"已记录 {bid[:8]} 的决策（{note_kind}）",
            }, ensure_ascii=False)
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str, str, result=bool)
    def recordDecision(self, build_id, kind, reason):
        if kind not in ("keep", "reject", "blend", "dead_end", "feedback"):
            return False
        text = (" ".join(reason.split()) or {"keep": "用户确认保留", "reject": "用户否决方向", "blend": "标记融合候选", "dead_end": "记录死胡同反例", "feedback": "体验反馈"}[kind])[:400]
        if self.demo:
            self._demo_decisions[build_id] = kind
            self.window.status_left.setText(f"已记录版本决策（{kind}）：{text}")
            self.publish()
            return True
        from nexus_core.product import Product
        try:
            Product(self.window.cwd).add_note(build_id, kind, text)
            self._product_key = None
            self.publish()
            return True
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return False

    @pyqtSlot(str, str, str, result=str)
    def stageFeedback(self, build_id, kind, body):
        from uuid import uuid4
        clean = body.strip()[:600]
        if not clean:
            return ""
        kind = kind if kind in ("feedback", "keep", "reject", "blend", "dead_end", "reference") else "feedback"
        if self.demo:
            fid = "fb-" + uuid4().hex[:8]
            self._demo_feedback.append({"id": fid, "build": build_id, "kind": kind, "body": clean})
            self.publish()
            return fid
        from nexus_core.product import Product
        try:
            Product(self.window.cwd).stage_feedback(build_id, kind, clean)
            self._product_key = None
            self.publish()
            return "ok"
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            return ""

    @pyqtSlot(str)
    def removeFeedback(self, feedback_id):
        if self.demo:
            self._demo_feedback = [f for f in self._demo_feedback if f["id"] != feedback_id]
            self.publish()
            return
        from nexus_core.product import Product
        try:
            with Product(self.window.cwd)._connect(write=True) as conn:
                if conn is not None:
                    conn.execute("DELETE FROM feedback_queue WHERE id=?", (feedback_id,))
            self._product_key = None
            self.publish()
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            pass

    @pyqtSlot(str, str)
    def setEditingComponent(self, build_id, selector):
        clean = selector.strip()[:120]
        self._editing_component = clean
        if self.demo or not build_id:
            self.publish()
            return
        from nexus_core.product import Product
        try:
            Product(self.window.cwd).save_draft(build_id, {"component": clean} if clean else {})
            self._product_key = None
        except (OSError, ValueError, DatabaseError, TypeError, AttributeError):
            pass
        self.publish()

    @pyqtSlot(result=str)
    def hostHealth(self):
        import shutil
        data = {"free_gb": round(shutil.disk_usage(self.window.cwd).free / 1024**3, 1)}
        try:
            from nexus_core.product_nodes import capacity
            cap = capacity()
            if cap:
                data.update(cap)
        except OSError:
            pass
        return json.dumps(data, ensure_ascii=False)

    @pyqtSlot()
    def ready(self):
        if self.web is not None:
            self.web.activate()
        self._last = ""
        self._synced = False
        self._section_hashes.clear()
        self._log_cursors.clear()
        self._log_edges.clear()
        self.publish_full(force=True)

    @pyqtSlot()
    def requestFullSync(self):
        """前端版本失步时主动请求完整状态快照回补。"""
        self.publish_full(force=True)

    @staticmethod
    def _section_digest(value) -> str:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return sha256(raw.encode("utf-8")).hexdigest()

    def _reset_log_tracking(self, stage_rows: dict[str, list[str]], run_token: tuple[str, str]) -> None:
        self._last_run_token = run_token
        self._log_cursors.clear()
        self._log_edges.clear()
        for key, rows in stage_rows.items():
            total = len(rows)
            self._log_cursors[key] = total
            if total > 0:
                self._log_edges[key] = (str(rows[0])[:120], str(rows[-1])[:120])
            else:
                self._log_edges[key] = ("", "")

    def _compute_log_deltas(self, stage_rows: dict[str, list[str]], run_token: tuple[str, str]) -> dict[str, dict]:
        run_changed = run_token != self._last_run_token
        deltas: dict[str, dict] = {}
        for key, rows in stage_rows.items():
            total = len(rows)
            prev_count = self._log_cursors.get(key, 0)
            prev_first, prev_last = self._log_edges.get(key, ("", ""))
            cur_first = str(rows[0])[:120] if total > 0 else ""
            cur_last = str(rows[-1])[:120] if total > 0 else ""

            if run_changed:
                if total > 0 or prev_count > 0:
                    deltas[key] = {
                        "from": 0,
                        "total": total,
                        "reset": True,
                        "lines": [str(row)[:2000] for row in rows[-36:]],
                    }
            elif total < prev_count:
                deltas[key] = {
                    "from": 0,
                    "total": total,
                    "reset": True,
                    "lines": [str(row)[:2000] for row in rows[-36:]],
                }
            elif prev_count > 0 and (
                total == 0
                or cur_first != prev_first
                or str(rows[prev_count - 1])[:120] != prev_last
            ):
                deltas[key] = {
                    "from": 0,
                    "total": total,
                    "reset": True,
                    "lines": [str(row)[:2000] for row in rows[-36:]],
                }
            elif total > prev_count:
                added = total - prev_count
                if added > 120:
                    deltas[key] = {
                        "from": max(0, total - 36),
                        "total": total,
                        "reset": True,
                        "lines": [str(row)[:2000] for row in rows[-36:]],
                    }
                else:
                    deltas[key] = {
                        "from": prev_count,
                        "total": total,
                        "reset": False,
                        "lines": [str(row)[:2000] for row in rows[prev_count:total]],
                    }

            self._log_cursors[key] = total
            self._log_edges[key] = (cur_first, cur_last)

        for stale in [k for k in self._log_cursors if k not in stage_rows]:
            self._log_cursors.pop(stale, None)
            self._log_edges.pop(stale, None)
        self._last_run_token = run_token
        return deltas

    def publish_full(self, *, force: bool = False):
        if not force and not self.window.isVisible():
            return False
        active = bool(self.demo or self.window._running or self.window._pending or INBOX.busy())
        if self.web is not None:
            self.web.sync_poll_rate(active)
        sections, stage_rows, run_token = self._build_state_parts()
        self._rev += 1
        snap = self._assemble_snapshot(sections, stage_rows, rev=self._rev)
        payload = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
        self._section_hashes = {name: self._section_digest(val) for name, val in sections.items()}
        self._reset_log_tracking(stage_rows, run_token)
        self._synced = True
        self._last = payload
        self.updated.emit(payload)
        return True

    def publish_delta(self, *, force: bool = False):
        if not force and not self.window.isVisible():
            return False
        active = bool(self.demo or self.window._running or self.window._pending or INBOX.busy())
        if self.web is not None:
            self.web.sync_poll_rate(active)
        if not self._synced:
            return self.publish_full(force=force)
        sections, stage_rows, run_token = self._build_state_parts()
        # 切换项目时直接推送完整帧，确保前端缓存和画布状态干净重置
        if run_token[0] != self._last_run_token[0]:
            return self.publish_full(force=force)
        patch: dict[str, object] = {}
        new_hashes: dict[str, str] = {}
        for name, val in sections.items():
            digest = self._section_digest(val)
            new_hashes[name] = digest
            if self._section_hashes.get(name) != digest:
                patch[name] = val
        log_deltas = self._compute_log_deltas(stage_rows, run_token)
        self._section_hashes = new_hashes
        if not patch and not log_deltas:
            return False
        base_rev = self._rev
        self._rev += 1
        delta_obj: dict[str, object] = {
            "baseRev": base_rev,
            "rev": self._rev,
            "patch": patch,
        }
        if log_deltas:
            delta_obj["logDeltas"] = log_deltas
        payload = json.dumps(delta_obj, ensure_ascii=False, separators=(",", ":"))
        self.deltaUpdated.emit(payload)
        return True

    def publish(self):
        if not self.window.isVisible():
            return
        if not self._synced:
            self.publish_full()
        else:
            self.publish_delta()

    @staticmethod
    def _distill_action(stage_key, status, rows, error, artifact, gate_info):
        if gate_info and gate_info.get("stage_key") == stage_key:
            return "⏸ 等待船长确认方向并放行下一棒"
        if error:
            return f"⚠ {str(error).splitlines()[0][:64]}"
        if status == "done":
            return f"✓ 已交付 {artifact}" if artifact else "✓ 本阶段已完成"
        if status in ("aborted", "cancelled"):
            return "已中止 · 可 @此Agent 重跑"
        if status == "failed":
            return "执行失败 · 点日志排查或 @纠偏"
        if status != "running":
            return ""
        for raw in reversed(rows[-14:]):
            ln = " ".join(str(raw).split())
            if not ln or ln.startswith(("```", "---", "===")):
                continue
            low = ln.lower()
            if ln.startswith("💭"):
                thought = ln.lstrip("💭 ").strip()
                return f"推理中 · {thought[:52]}" if thought else "引擎正在深度推理…"
            if ln.startswith("· →") or ln.startswith("→ "):
                return f"调用工具 {ln.lstrip('· ').strip()[:54]}"
            if any(k in low for k in ("read", "reading", "读取", "查看", "inspect", "cat ", "get-content")):
                return f"正在读取上下文 · {ln[:48]}"
            if any(k in low for k in ("edit", "write", "patch", "apply", "修改", "写入", "创建")):
                return f"正在修改文件 · {ln[:48]}"
            if any(k in low for k in ("pytest", "test", "npm ", "node ", "python", "cargo", "测试", "验证", "pwsh")):
                return f"正在运行校验 · {ln[:48]}"
            if any(k in ln for k in ("启动", "唤醒", "纠偏", "方案", "拆解", "规划", "审校")):
                return ln[:56]
            return f"输出中 · {ln[:50]}"
        return "已启动本地 CLI，等待首条输出…"

    def _build_state_parts(self):
        window = self.window
        info = window.current
        view_only = window.cwd != window.engine_cwd
        gate_info = dict(INBOX.pending_gate) if (not self.demo and INBOX.pending_gate) else None
        stages_meta = []
        stage_rows: dict[str, list[str]] = {}
        now = time.time()
        for key, card in window.lanes.cards.items():
            view = card.view
            state = info.stages.get(key) if info else None
            rows = card.stream.toPlainText().splitlines() if self.demo else list(card._content_rows)
            if view.status == "idle" or (view_only and info is None):
                rows = []
            eff_status = "idle" if view_only and info is None else view.status
            elapsed = view.elapsed
            if eff_status == "running" and not elapsed:
                started = window._stage_started_at.get(key)
                if started:
                    elapsed = round(max(0.0, now - started), 1)
            artifact_name = (Path(state.artifact).name if state and state.artifact
                             and eff_status != "idle" else "")
            stage_rows[key] = rows
            stages_meta.append({
                "key": key, "index": view.index, "name": view.name,
                "role": view.sub, "engine": view.engine,
                "selectedEngine": window.slots[key][0],
                "status": eff_status,
                "baton": view.baton and (not view_only or info is not None),
                "elapsed": elapsed, "attempt": view.attempt,
                "stamp": view.stamp, "error": view.error,
                "artifact": artifact_name,
                "action": self._distill_action(key, eff_status, rows, view.error, artifact_name, gate_info),
                "lines": len(rows),
            })
        selected = window._selected_cp
        queued = INBOX.queued() if not self.demo and not view_only else []
        status = window.status_left.text()
        project_name = window.cwd.name or str(window.cwd)
        run_id = (info.run_id if info else window.title.capsule.run.text() if self.demo
                  else window._pending_run_id)
        sections = {
            "product": self.product_summary(),
            "chrome": {
                "project": project_name, "demo": self.demo,
                "run": run_id,
                "title": info.title if info else "",
                "phase": ("interrupted" if info and info.active and not window._running
                          else info.phase if info else ""),
                "result": info.result_status if info else "",
                "started": _run_started(info) if window._running else 0,
                "elapsed": (info.total_seconds if info else sum(stage["elapsed"] for stage in stages_meta)),
                "running": (any(stage["status"] == "running" for stage in stages_meta) if self.demo
                            else (window._running or INBOX.busy()) and not view_only),
                "busy": not window.title.capsule.busy.isHidden(),
                "gate": False if self.demo else bool(window._pending),
                "gateInfo": gate_info,
                "stepGate": bool(INBOX.step_gate),
                "pendingSteers": [] if self.demo else INBOX.pending_steers(),
                "lastTerminalLine": getattr(window, "_last_terminal_line", ""),
                "viewOnly": view_only, "status": status, "retry": _retry_status(status),
                "projectSwitchPending": window._next_engine == window.cwd,
                "engineProject": window.engine_cwd.name,
                "dark": theme.is_dark(),
                "board": window._board,
            },
            "events": list(getattr(window, "_recent_events", [])[-16:]),
            "stagesMeta": stages_meta,
            "timeline": {
                "selected": selected.index if info and selected in info.checkpoints else None,
                "progress": window.timeline.progress,
                "ticks": [{"label": tick.label, "index": tick.index, "kind": tick.kind}
                          for tick in window.timeline.ticks] if info else [],
                "human": [{"count": item.get("count", 0), "ts": item.get("ts", "")}
                          for item in window.timeline.human],
            },
            "queue": {
                "queue": [text[:100] for text in queued[:6]],
                "queueSize": len(queued),
            },
            "dag": {
                "dag": self._dag() if window._board else [],
                "dagProgress": self._dag_progress() if window._board else {},
                "dagModes": MODES,
                "dagPrimaryModes": list(PRIMARY_MODES),
                "dagBatches": window._dag_catalog if window._board else [],
                "dagBatch": window._dag_selected,
            },
            "canvasNodeStates": self._canvas_node_states(),
        }
        return sections, stage_rows, (str(window.cwd), str(run_id or ""))

    def _canvas_node_states(self) -> dict[str, dict]:
        if self.demo:
            return dict(getattr(self, "_demo_canvas_node_states", {}))
        tasks_dir = self.window.cwd / ".nexus" / "tasks"
        if not tasks_dir.is_dir():
            self._canvas_nodes_cache_key = None
            self._canvas_nodes_cache = {}
            return {}
        try:
            entries = sorted(tasks_dir.glob("TASK-*.md"))
            stamp = (
                str(tasks_dir),
                tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in entries),
            )
        except OSError:
            return {}
        if stamp == getattr(self, "_canvas_nodes_cache_key", None):
            return dict(getattr(self, "_canvas_nodes_cache", {}))
        try:
            from nexus_core import dag_engine
            cards = dag_engine.load_cards(self.window.cwd)
        except Exception:
            cards = []
        canvas_cards = [c for c in cards if getattr(c, "canvas_node_id", "")]
        if not canvas_cards:
            self._canvas_nodes_cache_key = stamp
            self._canvas_nodes_cache = {}
            return {}
        latest_wf = max(c.workflow_id for c in canvas_cards)
        result: dict[str, dict] = {}
        for card in canvas_cards:
            if card.workflow_id != latest_wf:
                continue
            result[card.canvas_node_id] = {
                "cardId": card.id,
                "workflowId": card.workflow_id,
                "roleId": card.role_id,
                "title": card.title,
                "status": card.status,
                "statusText": STATUS_LABELS.get(card.status, card.status),
                "engine": card.engine,
                "detail": card.detail,
                "runId": card.run_id,
                "artifact": card.artifact,
            }
        self._canvas_nodes_cache_key = stamp
        self._canvas_nodes_cache = result
        return dict(result)

    @staticmethod
    def _assemble_snapshot(sections: dict, stage_rows: dict[str, list[str]], *, rev: int = 0) -> dict:
        stages = [
            {**meta, "log": "\n".join(str(row)[:2000] for row in stage_rows.get(meta["key"], [])[-36:])}
            for meta in sections["stagesMeta"]
        ]
        return {
            "rev": rev,
            "product": sections["product"],
            **sections["chrome"],
            "events": sections["events"],
            "stages": stages,
            **sections["timeline"],
            **sections["queue"],
            **sections["dag"],
            "canvasNodeStates": sections.get("canvasNodeStates", {}),
        }

    def snapshot(self):
        sections, stage_rows, _ = self._build_state_parts()
        return self._assemble_snapshot(sections, stage_rows, rev=self._rev)

    def _dag(self):
        board = self.window.board
        return [{"id": card.id, "title": card.title, "status": card.status,
                 "statusText": STATUS_LABELS.get(card.status, card.status),
                 "kindText": ROLES.get(card.kind, ""),
                 "detail": card.detail,
                 "deps": card.depends_on, "x": rect.x(), "y": rect.y()}
                for card in board.cards.values() if (rect := board._rects.get(card.id))]

    def _dag_progress(self) -> dict:
        cards = list(self.window.board.cards.values())
        if not cards:
            return {}
        running = [c for c in cards if c.status == "running"]
        return {
            "total": len(cards),
            "done": sum(1 for c in cards if c.status == "done"),
            "running": len(running),
            "failed": sum(1 for c in cards if c.status == "failed"),
            "blocked": sum(1 for c in cards if c.status == "blocked"),
            "pending": sum(1 for c in cards if c.status == "pending"),
            "activeTitles": [c.title[:24] for c in running[:3]],
        }

    @pyqtSlot(str, str, result=bool)
    def submit(self, text, mode):
        if self.demo:
            goal = " ".join(text.split())[:48]
            if not goal:
                return False
            self._demo_counter += 1
            num = self._demo_counter
            parents = [b["id"] for b in self._demo_builds if b["shortId"] in text or b["id"] in text]
            if not parents and self._demo_builds:
                parents = [self._demo_builds[0]["id"]]
            max_x = max((b["x"] for b in self._demo_builds), default=120)
            self._demo_builds.insert(0, {
                "id": f"demo-v{num}",
                "shortId": f"v{num} · 候选",
                "goal": goal,
                "kind": "candidate",
                "stable": False,
                "confirmed": False,
                "x": min(max_x + 280, 120 + (num - 1) * 280),
                "y": 40,
                "parents": parents[:4],
            })
            self.window.status_left.setText(f"演示画布已生成新候选分支 v{num}：{goal}")
            self.publish()
            return True
        return self.window._submit_input(text, mode)

    @pyqtSlot(str, result=str)
    def dagDetails(self, card_id):
        card = self.window.board.card(card_id) if getattr(self.window, "board", None) is not None else None
        if card is None:
            try:
                from nexus_core import dag_engine
                card = next((c for c in dag_engine.load_cards(self.window.cwd) if c.id == card_id), None)
            except Exception:
                card = None
        if card is None:
            return "{}"
        result = {}
        artifact = card.artifact_path(self.window.cwd)
        if artifact:
            try:
                result = json.loads(artifact.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result = {"summary": "结果文件无法读取"}
        return json.dumps({"id": card.id, "title": card.title, "goal": card.goal,
                           "acceptance": card.acceptance, "detail": card.detail,
                           "tests": card.test_commands, "run": card.run_id,
                           "rawStatus": card.status,
                           "canRetry": (
                               card.status in ("failed", "blocked", "cancelled")
                               and not self.demo
                               and self.window.cwd == self.window.engine_cwd
                           ),
                           "status": STATUS_LABELS.get(card.status, card.status),
                           "result": result}, ensure_ascii=False)

    @pyqtSlot(str, str, result=bool)
    def retryDagCard(self, card_id, hint=""):
        """Retry a single failed/blocked DAG card in place, reusing completed upstream cards."""
        if self.demo or self.window._pending:
            return False
        if self.window.cwd != self.window.engine_cwd:
            return False
        cid = str(card_id or "").strip()
        if not cid or any(ch.isspace() for ch in cid):
            return False
        clean_hint = " ".join(str(hint or "").split())[:600]
        cmd = f"/dag --retry={cid}" + (f" {clean_hint}" if clean_hint else "")
        return bool(self.window._submit(cmd))

    @pyqtSlot(str, str)
    def act(self, name, value):
        window = self.window
        if name == "studio":
            if (self.demo or window.cwd == window.engine_cwd) and not window._pending:
                window.open_candidates(value)
            return
        if name == "candidates":
            window.open_candidates()
            return
        actions = {
            "palette": window.open_palette, "projects": window.open_projects, "left": window.toggle_left,
            "right": window.toggle_right, "settings": window.open_settings,
            "theme": window.toggle_theme, "export": window.export_report,
            "background": window.showMinimized, "close": window.close,
            "maximize": window.toggle_max,
            "drag": lambda: window.windowHandle().startSystemMove(),
            "single": lambda: window.toggle_board(False), "dag": lambda: window.toggle_board(True),
            "live": self._return_to_run,
        }
        if name in actions:
            actions[name]()
        elif (name == "interrupt" and not self.demo and window.cwd == window.engine_cwd
              and (window._running or INBOX.busy())):
            window._interrupt()
        elif name == "dagItem" and value in window.board.cards:
            window._show_dag_card(value)
        elif name == "dagBatch":
            window._select_dag_batch(value)
        elif name == "dagRun" and (card := window.board.card(value)) and card.run_id:
            window.open_run(card.run_id)
            if window.current and window.current.run_id == card.run_id:
                window.toggle_board(False)
        elif name in ("checkpoint", "resumeCommand", "shadow") and value.isdecimal() and len(value) < 8:
            callback = {"checkpoint": window._scrub, "resumeCommand": window._branch,
                        "shadow": window._human_selected}[name]
            callback(int(value))
        self.publish()

    def _return_to_run(self):
        if self.window.current:
            self.window._selected_cp = None
            self.window.right.rollback.setEnabled(False)
            self.window.load_run(self.window.current)

    @pyqtSlot(result=str)
    def engineRoutes(self):
        return json.dumps(self.window.engine_routes(), ensure_ascii=False)

    @pyqtSlot(str, str, result=str)
    def selectEngine(self, role, engine):
        error = self.window.select_engine(role, engine)
        self.publish()
        return json.dumps({"error": error, "routes": self.window.engine_routes()}, ensure_ascii=False)

    @pyqtSlot(bool, result=str)
    def setAllowUncontained(self, enabled):
        error = self.window.set_allow_uncontained_worker(bool(enabled))
        self.publish()
        return json.dumps({"error": error, "routes": self.window.engine_routes()}, ensure_ascii=False)

    @pyqtSlot(result=str)
    def engineRadar(self):
        """On-demand three-engine win-rate & cost-efficiency radar snapshot (never pushed in state delta)."""
        from nexus_core import engine_radar

        if self.demo:
            return json.dumps({
                "ok": True,
                "policy": "balanced",
                "policies": ["fixed", "balanced", "economy"],
                "domains": [{"id": d, "label": engine_radar.DOMAIN_LABELS[d]} for d in engine_radar.DOMAINS],
                "windowDays": 30,
                "totalSamples": 18,
                "canManage": False,
                "engines": [
                    {
                        "engine": "codex",
                        "samples": 8,
                        "overallWinRate": 0.875,
                        "avgSeconds": 19.4,
                        "cooldown": False,
                        "cooldownRemainingSec": 0,
                        "domains": {
                            "code_refactor": {"score": 84.2, "winRate": 0.9, "avgSeconds": 22.0, "samples": 5},
                            "ops_build": {"score": 88.0, "winRate": 0.85, "avgSeconds": 15.0, "samples": 3},
                        },
                    },
                    {
                        "engine": "claude",
                        "samples": 6,
                        "overallWinRate": 0.833,
                        "avgSeconds": 24.0,
                        "cooldown": False,
                        "cooldownRemainingSec": 0,
                        "domains": {
                            "analysis_review": {"score": 82.5, "winRate": 0.86, "avgSeconds": 21.0, "samples": 4},
                            "ui_visual": {"score": 80.1, "winRate": 0.80, "avgSeconds": 28.0, "samples": 2},
                        },
                    },
                    {
                        "engine": "agy",
                        "samples": 4,
                        "overallWinRate": 0.78,
                        "avgSeconds": 14.5,
                        "cooldown": False,
                        "cooldownRemainingSec": 0,
                        "domains": {
                            "ui_visual": {"score": 83.4, "winRate": 0.82, "avgSeconds": 14.5, "samples": 4},
                        },
                    },
                ],
            }, ensure_ascii=False)
        try:
            snap = engine_radar.radar_snapshot(self.window.cwd)
            snap["canManage"] = bool(self.window.cwd == self.window.engine_cwd)
            return json.dumps(snap, ensure_ascii=False)
        except (OSError, ValueError, TypeError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, result=str)
    def setRoutingPolicy(self, policy):
        """Update per-project adaptive routing policy (fixed | balanced | economy)."""
        if self.demo:
            return json.dumps({"ok": False, "error": "演示模式不支持修改路由策略"}, ensure_ascii=False)
        if self.window.cwd != self.window.engine_cwd:
            return json.dumps({"ok": False, "error": "查看模式禁止修改路由策略"}, ensure_ascii=False)
        from nexus_core import config_schema, engine_radar

        try:
            saved = config_schema.set_routing_policy(self.window.cwd, policy)
            snap = engine_radar.radar_snapshot(self.window.cwd)
            snap["canManage"] = True
            return json.dumps({"ok": True, "policy": saved, "radar": snap}, ensure_ascii=False)
        except (OSError, ValueError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, result=str)
    def commands(self, scope):
        self._commands = self.window._palette_commands(scope)
        return json.dumps([{"title": command.title, "detail": command.hint}
                           for command in self._commands], ensure_ascii=False)

    @pyqtSlot(int)
    def command(self, index):
        commands, self._commands = self._commands, []
        if 0 <= index < len(commands):
            commands[index].callback()
            self.publish()

    @pyqtSlot(str, str, result=str)
    def inspect(self, key, tab):
        card = self.window.lanes.cards.get(key)
        if card is None:
            return ""
        info = self.window.current
        if tab == "diff" and info:
            try:
                with (info.path / "patch.diff").open(encoding="utf-8", errors="replace") as handle:
                    return handle.read(240_000)
            except OSError:
                return ""
        if tab == "artifact" and info:
            return {"strategist": info.brief, "commander": info.plan, "worker": info.exec_text}[key]
        if tab == "log":
            if self.demo:
                return card.stream.toPlainText()
            file_log = runstore.read_stage_log(info, key) if info else ""
            mem_log = "\n".join(card._content_rows)[-400_000:]
            if card.view.status == "running" and len(mem_log) >= len(file_log):
                return mem_log
            return file_log or mem_log
        return ""

    @pyqtSlot(str)
    def copy(self, text):
        QApplication.clipboard().setText(text[:400_000])

    # --- All-in-One Card Spatial Studio Backend Slots ---

    def _studio_file(self):
        return self.window.cwd / ".nexus" / "product" / "canvas_studio.json"

    def _spec_file(self):
        return self.window.cwd / ".nexus" / "spec.md"

    def _presets_file(self):
        return self.window.cwd / ".nexus" / "product" / "workflow_presets.json"

    @pyqtSlot(result=str)
    def loadCanvasStudio(self):
        if self.demo:
            data = getattr(self, "_demo_studio", None) or {}
            return json.dumps(data, ensure_ascii=False)
        path = self._studio_file()
        data = {}
        try:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
        except (OSError, ValueError):
            data = {}
        spec_path = self._spec_file()
        try:
            if spec_path.is_file() and not data.get("specMarkdown"):
                data["specMarkdown"] = spec_path.read_text(encoding="utf-8")[:200_000]
        except OSError:
            pass
        return json.dumps(data, ensure_ascii=False)

    @pyqtSlot(str, result=bool)
    def saveCanvasStudio(self, payload_json):
        try:
            data = json.loads(payload_json)
            if not isinstance(data, dict):
                return False
        except ValueError:
            return False
        if self.demo:
            self._demo_studio = data
            return True
        path = self._studio_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except OSError:
            return False

    @pyqtSlot(str, result=str)
    def saveSpecDoc(self, markdown):
        text = (markdown or "").strip()[:200_000]
        if self.demo:
            studio = getattr(self, "_demo_studio", None) or {}
            studio["specMarkdown"] = text
            self._demo_studio = studio
            self.window.status_left.setText("规格文档已更新（演示模式）")
            return json.dumps({"ok": True, "path": ".nexus/spec.md"}, ensure_ascii=False)
        spec_path = self._spec_file()
        try:
            spec_path.parent.mkdir(parents=True, exist_ok=True)
            spec_path.write_text(text + "\n", encoding="utf-8")
            self.window.status_left.setText(f"规格文档已保存至 {spec_path.name}")
            return json.dumps({"ok": True, "path": str(spec_path)}, ensure_ascii=False)
        except OSError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @pyqtSlot(str, str, str, result=str)
    def grillQuestion(self, user_text, params_json, history_json):
        """Structured /grill-me agent follow-up; never terminates until user explicitly ends."""
        try:
            params = json.loads(params_json or "{}")
            hist = json.loads(history_json or "[]")
        except ValueError:
            params, hist = {}, []
        turn = sum(1 for m in hist if isinstance(m, dict) and m.get("role") == "user")
        clean = " ".join((user_text or "").split())
        updates = {}
        lower = clean.lower()
        if any(k in clean for k in ("暗色", "深色", "黑", "暗黑", "赛博")):
            updates["theme"] = "dark"
        elif any(k in clean for k in ("浅色", "亮色", "白", "纸感")):
            updates["theme"] = "light"
        if any(k in clean for k in ("紧凑", "信息密集", "专业工具", "效率")):
            updates["density"] = "compact"
        elif any(k in clean for k in ("宽松", "留白", "极简")):
            updates["density"] = "airy"
        if any(k in clean for k in ("本地", "离线", "隐私", "不联网")):
            updates["storage"] = "local_offline"
        if any(k in clean for k in ("桌面", "exe", "客户端", "windows")):
            updates["platform"] = "desktop"
        elif any(k in lower for k in ("web", "网页", "浏览器")):
            updates["platform"] = "web"

        bank = [
            (
                "已记下你的想法。先定最核心的一刀：用户打开软件后的**第一屏直接做什么动作**，最不能容忍的卡点是什么？",
                ["拖入/选择文件直接处理", "空白画布直接创作", "打开本地代码库直接改造", "搜索/命令面板驱动"],
            ),
            (
                "视觉与交互手感上，你更偏向哪一种操作节奏？（也可以直接拖左侧「捏脸滑块」实时看效果）",
                ["极简零干扰，高频操作一步到位", "高密度专业工作台，快捷键拉满", "卡片化自由拼装，可视化拖拽"],
            ),
            (
                "碰到**异常或危险操作**（例如重名覆盖、大文件卡顿、误删数据、强退恢复）时，你希望软件怎么兜底？",
                ["操作前先预览差异 + 一键撤销", "自动保留快照，随时回滚", "严格拦截危险动作并给明确原因"],
            ),
            (
                "关于**数据与运行边界**：需要纯本地离线零外发，还是允许导入导出特定格式？有没有明确「绝不要做」的功能？",
                ["纯本地离线，禁止联网上传", "支持 JSON/CSV/HTML 导入导出", "禁止复杂登录/广告/臃肿弹窗"],
            ),
            (
                "最后核对一下**验收标准**：做到什么程度你会觉得「这版真顺手，可以直接用」？你也可以继续追问或直接点下方「结束询问，生成规格文档」。",
                ["核心流程 3 步内完成、0 报错", "200+ 条数据下依然流畅不卡顿", "界面精致、暗亮色都好看"],
            ),
        ]
        idx = min(turn, len(bank) - 1)
        if turn >= len(bank):
            reply = f"已把「{clean[:40]}」纳入需求细节。还有哪些具体交互、快捷键或边界场景需要继续打磨？（我会一直陪你细化，直到你点击「结束询问，生成规格文档」）"
            options = ["再细化一条核心交互", "补充一条性能/数据约束", "补充一条禁做项"]
        else:
            reply, options = bank[idx]
        return json.dumps({
            "reply": reply,
            "options": options,
            "paramUpdates": updates,
            "turn": turn + 1,
        }, ensure_ascii=False)

    @pyqtSlot(str, str, result=str)
    def autoComposeWorkflow(self, spec_text, preset_key):
        """Built-in orchestrator agent: compose optimal Agent cards & wires."""
        text = (spec_text or "").lower()
        key = (preset_key or "auto").strip().lower()
        if key == "auto":
            if any(k in text for k in ("bug", "修复", "本地项目", "重构", "模块")):
                key = "local_fix"
            elif any(k in text for k in ("快速", "原型", "简单", "小工具")):
                key = "speed"
            elif any(k in text for k in ("对比", "两个版本", "赛马", "方案")):
                key = "race"
            else:
                key = "balanced"

        presets = {
            "speed": {
                "name": "极速单兵 · Pi 直出",
                "rationale": "轻量小工具/快速试错，用 Pi 直接落地成品，延迟最低。",
                "nodes": [
                    {
                        "id": "ag-pi",
                        "engine": "pi",
                        "role": "代码实现",
                        "prompt": "严格按规格文档快速落地完整可交互成品，打通真实状态流转、空状态与异常兜底，亲自自验后交付，不改无关文件。",
                        "x": 1180,
                        "y": 170,
                    },
                ],
                "wires": [{"from": "card-spec", "to": "ag-pi"}],
            },
            "local_fix": {
                "name": "本地精准改造 · Claude 军师 → Claude 主指挥 → Codex 执行",
                "rationale": "先由军师理清需求边界，主指挥核对源码出方案，再交 Codex 在沙箱内精准实现并自测。",
                "nodes": [
                    {
                        "id": "ag-claude",
                        "engine": "claude",
                        "role": "架构规划",
                        "prompt": "梳理用户目标、核心体验、显性/隐性边界与验收标准；明确「做什么、不做什么、怎么验」，输出无歧义规格交接给主指挥，不写实现代码。",
                        "x": 1100,
                        "y": 140,
                    },
                    {
                        "id": "ag-commander",
                        "engine": "claude",
                        "role": "主指挥",
                        "prompt": "只读核对真实源码与上游规格，拆出写集互斥、顺序清晰的文件级改动清单与可复制验收命令；明确执行者与助理边界，不留模糊技术决策。",
                        "x": 1414,
                        "y": 140,
                    },
                    {
                        "id": "ag-codex",
                        "engine": "codex",
                        "role": "代码实现",
                        "prompt": "严格按主指挥任务书与分配写集精准修改，打通边界兜底并自跑全部验收命令贴出真实输出，不改无关文件、不执行 Git 提交。",
                        "x": 1728,
                        "y": 140,
                    },
                ],
                "wires": [
                    {"from": "card-spec", "to": "ag-claude"},
                    {"from": "ag-claude", "to": "ag-commander"},
                    {"from": "ag-commander", "to": "ag-codex"},
                ],
            },
            "race": {
                "name": "双分支赛马 · Gemini + Claude 并行出稿 → Codex 融合",
                "rationale": "视觉探索与交互架构并行推进，最后由 Codex 融合两家所长落地。",
                "nodes": [
                    {
                        "id": "ag-gemini",
                        "engine": "gemini",
                        "role": "视觉设计",
                        "prompt": "定义信息层级、版式网格、配色对比度、留白节奏与微动效手感；保持领域原生感，剔除模板化套壳，输出下游可直接落地的视觉约束。",
                        "x": 1120,
                        "y": 80,
                    },
                    {
                        "id": "ag-claude",
                        "engine": "claude",
                        "role": "架构规划",
                        "prompt": "梳理核心状态流、数据边界、异常恢复与可复核验收标准；明确保护项与明确不做项，输出高可靠架构规格给下游融合。",
                        "x": 1120,
                        "y": 270,
                    },
                    {
                        "id": "ag-codex",
                        "engine": "codex",
                        "role": "代码实现",
                        "prompt": "融合上游视觉约束与架构规格高完成度落地，打通真实状态流转、防误触与异常兜底，自跑验收并附真实结果，不改无关文件。",
                        "x": 1420,
                        "y": 175,
                    },
                ],
                "wires": [
                    {"from": "card-spec", "to": "ag-gemini"},
                    {"from": "card-spec", "to": "ag-claude"},
                    {"from": "ag-gemini", "to": "ag-codex"},
                    {"from": "ag-claude", "to": "ag-codex"},
                ],
            },
            "balanced": {
                "name": "黄金铁三角 · Claude 架构 → Codex 实现 → Gemini 视觉审校",
                "rationale": "兼顾架构稳健、代码可靠与界面精致度的默认最优组合。",
                "nodes": [
                    {
                        "id": "ag-claude",
                        "engine": "claude",
                        "role": "架构规划",
                        "prompt": "梳理用户目标、核心体验、显性/隐性边界与验收标准；明确「做什么、不做什么、怎么验」，输出下游可直接拆解落地的规格交接，不写实现代码。",
                        "x": 1100,
                        "y": 160,
                    },
                    {
                        "id": "ag-codex",
                        "engine": "codex",
                        "role": "代码实现",
                        "prompt": "严格按上游规格与分配写集高完成度落地，打通真实状态流转、空状态、异常兜底与防误触；自跑全部验收项并附真实结果，不改无关文件、不执行 Git 提交。",
                        "x": 1380,
                        "y": 160,
                    },
                    {
                        "id": "ag-gemini",
                        "engine": "gemini",
                        "role": "视觉审校",
                        "prompt": "对照真实界面与验收标准逐项核查排版对齐、视觉层次、配色对比度、深浅色与动效节奏；指出具体组件与可落地修法，拒绝模板化堆砌，发现硬伤直接退回。",
                        "x": 1660,
                        "y": 160,
                    },
                ],
                "wires": [
                    {"from": "card-spec", "to": "ag-claude"},
                    {"from": "ag-claude", "to": "ag-codex"},
                    {"from": "ag-codex", "to": "ag-gemini"},
                ],
            },
        }
        chosen = presets.get(key, presets["balanced"])
        return json.dumps({"key": key, **chosen}, ensure_ascii=False)

    @pyqtSlot(result=str)
    def listWorkflowPresets(self):
        defaults = [
            {"id": "balanced", "name": "黄金铁三角（Claude→Codex→Gemini）", "builtin": True},
            {"id": "speed", "name": "极速单兵（Pi 直出）", "builtin": True},
            {"id": "local_fix", "name": "本地精准改造（Claude→Claude→Codex）", "builtin": True},
            {"id": "race", "name": "双分支赛马（Gemini+Claude→Codex）", "builtin": True},
        ]
        custom = []
        if self.demo:
            custom = list(getattr(self, "_demo_presets", []))
        else:
            path = self._presets_file()
            try:
                if path.is_file():
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        custom = raw
            except (OSError, ValueError):
                pass
        return json.dumps(defaults + custom, ensure_ascii=False)

    @pyqtSlot(str, str, result=bool)
    def saveWorkflowPreset(self, name, graph_json):
        clean = " ".join((name or "").split())[:48]
        if not clean:
            return False
        try:
            graph = json.loads(graph_json)
        except ValueError:
            return False
        from uuid import uuid4
        entry = {"id": "custom-" + uuid4().hex[:6], "name": clean, "builtin": False, "graph": graph}
        if self.demo:
            items = list(getattr(self, "_demo_presets", []))
            items.append(entry)
            self._demo_presets = items
            return True
        path = self._presets_file()
        try:
            existing = []
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    existing = raw
            existing.append(entry)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except OSError:
            return False

    @pyqtSlot(result=str)
    def scanProjectModules(self):
        """Scan local workspace top-level modules/files for the Module Lock Card."""
        root = self.window.cwd
        skip = {".git", ".nexus", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache"}
        items = []
        try:
            entries = sorted(root.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            for entry in entries:
                if entry.name in skip or entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    count = sum(1 for _ in entry.rglob("*") if _.is_file())
                    items.append({"path": entry.name + "/", "kind": "dir", "meta": f"{min(count, 999)} 文件"})
                else:
                    size_kb = max(1, round(entry.stat().st_size / 1024))
                    items.append({"path": entry.name, "kind": "file", "meta": f"{size_kb} KB"})
                if len(items) >= 28:
                    break
        except OSError:
            pass
        return json.dumps({"root": root.name or str(root), "items": items}, ensure_ascii=False)

    @pyqtSlot(bool, result=bool)
    def setStepGate(self, enabled):
        flag = INBOX.set_step_gate(bool(enabled))
        self.window.status_left.setText(
            "船长模式：每步确认（每棒完成后停下等你放行或 @纠偏）" if flag
            else "自动直跑：全流程不中断直达终点（仍可随时 @纠偏）"
        )
        self.window.record_event("切换航行模式：" + ("每步确认" if flag else "自动直跑"), "info")
        self.publish()
        return flag

    @pyqtSlot(str, str, result=str)
    def resolveGate(self, decision, note):
        if self.demo or not self.window._pending:
            return json.dumps({"ok": False, "error": "当前没有等待确认的航点"}, ensure_ascii=False)
        pending = dict(INBOX.pending_gate or {})
        dec = (decision or "").strip().lower()
        clean_note = (note or "").strip()
        if dec in ("continue", "ok", "approve", "enter"):
            key = pending.get("confirm") or "ENTER"
            self.window._gate_answer(key)
            return json.dumps({"ok": True, "detail": "已放行，正在移交下一棒 Agent…"}, ensure_ascii=False)
        if dec in ("retry", "revise", "e"):
            if not clean_note:
                return json.dumps({"ok": False, "error": "请先输入修改意见"}, ensure_ascii=False)
            self.window._gate_answer("e", clean_note)
            return json.dumps({"ok": True, "detail": "已将修改意见交回本阶段重跑"}, ensure_ascii=False)
        self.window._gate_answer("q" if "q" in (pending.get("choices") or []) else "")
        return json.dumps({"ok": True, "detail": "已中止本次航行"}, ensure_ascii=False)

    @pyqtSlot(str, str, result=bool)
    def runCanvasWorkflow(self, workflow_json, prompt_text):
        """Sync canvas Agent workflow to real engine slots & execute."""
        if not self.demo and self.window.cwd.resolve() != self.window.engine_cwd.resolve():
            msg = "当前处于查看模式，请点左上角切回执行项目后再运行编排"
            self.window.status_left.setText(msg)
            self.window.record_event(msg, "error")
            self.publish()
            return False
        if not self.demo and self.window._pending:
            msg = "当前正停在船长航点等待确认，请先点「放行下一棒」或「中止」"
            self.window.status_left.setText(msg)
            self.window.record_event(msg, "warn")
            self.publish()
            return False
        if not self.demo:
            try:
                import guard_bridge
                ok_pf, reason = guard_bridge.preflight(self.window.cwd)
                if not ok_pf:
                    msg = f"副本治理拦截：{reason.splitlines()[0] if reason else '目标目录非 active 根'}"
                    self.window.status_left.setText(msg)
                    self.window.record_event(msg, "error")
                    self.publish()
                    return False
            except Exception:
                pass
        try:
            wf = json.loads(workflow_json or "{}")
        except ValueError:
            wf = {}
        nodes = wf.get("nodes") if isinstance(wf, dict) else []
        wires = wf.get("wires") if isinstance(wf, dict) else []
        summary_text = (prompt_text or "").strip()
        if not summary_text:
            summary_text = "按画布规格文档与编排工作流生成新版本"

        from nexus_core import dag_engine, dag_workflows

        if isinstance(nodes, list) and dag_workflows.needs_canvas_dag(nodes, wires):
            workflow_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f-") + "canvas"
            try:
                cards, constraints = dag_workflows.compile_canvas_workflow(
                    nodes, wires, summary_text, workflow_id
                )
            except dag_engine.DagError as exc:
                msg = f"画布多角色编排编译失败：{exc}"
                self.window.status_left.setText(msg)
                self.window.record_event(msg, "error")
                self.publish()
                return False

            for card in cards:
                if card.kind in dag_workflows.WORK_KINDS and card.engine and card.engine != "codex":
                    self.window.set_allow_uncontained_worker(True)

            if self.demo:
                self._demo_canvas_node_states = {
                    card.canvas_node_id: {
                        "cardId": card.id,
                        "workflowId": workflow_id,
                        "roleId": card.role_id,
                        "title": card.title,
                        "status": "done",
                        "statusText": STATUS_LABELS["done"],
                        "engine": card.engine,
                        "detail": "演示模式已按独立角色节点完成执行",
                        "runId": workflow_id,
                        "artifact": "",
                    }
                    for card in cards
                    if card.canvas_node_id
                }
                return self.submit(summary_text, "standard")

            run_dir = self.window.cwd / ".nexus" / "runs" / workflow_id
            run_dir.mkdir(parents=True, exist_ok=True)
            state_path = run_dir / "state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "phase": "planned",
                        "requirement": summary_text,
                        "stages": {},
                        "repair_round": 0,
                        "last_error": "",
                        "result_status": "pending",
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            plan_path = run_dir / "dag-plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "workflow_id": workflow_id,
                        "goal": summary_text,
                        "mode": "orchestrate",
                        "constraints": constraints,
                        "tasks": [card.as_dict() for card in cards],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            dag_engine.write_cards(self.window.cwd, cards)
            self._canvas_nodes_cache_key = None
            self.window.record_event(
                f"已编译 {len(cards)} 个独立角色节点为画布 DAG（{workflow_id}）", "info"
            )
            return self.submit(f'/dag --file "{plan_path}"', "standard")

        role_map = {
            "架构规划": "strategist",
            "视觉设计": "strategist",
            "军师": "strategist",
            "主指挥": "commander",
            "视觉审校": "commander",
            "测试挑错": "commander",
            "代码实现": "worker",
            "执行者": "worker",
        }
        stage_labels = {"strategist": "军师", "commander": "主指挥", "worker": "执行者"}
        agent_directives = []
        if isinstance(nodes, list):
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                eng = str(node.get("engine") or "").lower()
                role_name = str(node.get("role") or "").strip()
                role = role_map.get(role_name, "")
                if eng in ("claude", "gemini", "codex", "agy", "pi") and role:
                    if role == "worker" and eng != "codex":
                        self.window.set_allow_uncontained_worker(True)
                    self.window.select_engine(role, eng)
                card_prompt = " ".join(str(node.get("prompt") or "").split())[:260]
                if card_prompt and role:
                    agent_directives.append(
                        f"- [{stage_labels.get(role, role)} · {eng or 'auto'} · {role_name}] {card_prompt}"
                    )
        if agent_directives and "【画布多 Agent 协作指令】" not in summary_text:
            summary_text += "\n\n【画布多 Agent 协作指令（各棒按对应职责执行）】\n" + "\n".join(agent_directives[:6])
        if not self.demo and not summary_text.startswith("/"):
            summary_text = "/task " + summary_text
        return self.submit(summary_text, "standard")

    def _active_stage_key(self) -> str:
        """返回当前正在运行的阶段 key（strategist / commander / worker），空闲返回空串。"""
        for key in ("strategist", "commander", "worker"):
            card = self.window.lanes.cards.get(key)
            if card is not None and card.view.status == "running":
                return key
        if self.window._running or INBOX.busy():
            idx = getattr(self.window, "_stage_index", 0)
            keys = ("strategist", "commander", "worker")
            if isinstance(idx, int) and 0 <= idx < len(keys):
                return keys[idx]
        return ""

    def _active_run_id(self) -> str:
        info = self.window.current
        if info and getattr(info, "run_id", ""):
            return str(info.run_id)
        return str(getattr(self.window, "_pending_run_id", "") or "")

    @pyqtSlot(str, result=bool)
    def cancelSteer(self, steer_id):
        if self.demo:
            return False
        removed = INBOX.remove_stage_steer(steer_id)
        if removed:
            self.window.status_left.setText("已撤回一条待生效纠偏指令")
            self.window.record_event("撤回待生效纠偏指令", "info")
            self.publish()
        return removed

    @pyqtSlot(str, str, result=str)
    def steerCurrent(self, text, mode="auto"):
        """Alt+Enter 实时软纠偏入口：Codex 执行者热注入，其他阶段默认无损挂载下一棒。"""
        clean_msg = (text or "").strip()
        if not clean_msg:
            return json.dumps({"ok": False, "error": "请输入纠偏内容"}, ensure_ascii=False)
        if self.demo:
            return self.steerAgent("codex", "执行者", "worker", clean_msg)
        if self.window.cwd.resolve() != self.window.engine_cwd.resolve():
            return json.dumps({"ok": False, "error": "当前为查看模式，请切回执行项目后再纠偏"}, ensure_ascii=False)
        if self.window._pending:
            pending = dict(INBOX.pending_gate or {})
            if pending.get("kind") == "waypoint":
                sk = pending.get("stage_key") or "commander"
                eng = pending.get("engine") or self.window.slots.get(sk, ["codex"])[0]
                return self.steerAgent(eng, pending.get("stage_name") or "", sk, clean_msg)
            return json.dumps({"ok": False, "error": "当前有高危审批门禁，请先处理审批后再纠偏"}, ensure_ascii=False)

        is_running = bool(self.window._running or INBOX.busy())
        if not is_running:
            return json.dumps({"ok": False, "error": "当前没有运行中的任务，请直接按 Enter 发送"}, ensure_ascii=False)

        running_sk = self._active_stage_key() or "strategist"
        stage_names = {"strategist": "军师", "commander": "主指挥", "worker": "执行者"}
        eng_names = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex", "agy": "AGY", "pi": "Pi"}
        steer_mode = (mode or "auto").strip().lower()

        # 正在跑 Codex worker 时直接走 L1 热注入
        worker_card = self.window.lanes.cards.get("worker")
        if (
            running_sk == "worker"
            and worker_card is not None
            and worker_card.view.status == "running"
            and worker_card.view.engine == "codex"
        ):
            return self.steerAgent("codex", "执行者", "worker", clean_msg)

        # 显式请求原棒重启，则对当前运行阶段执行 L3 无损原地重跑
        if steer_mode == "restart":
            cur_eng = self.window.slots.get(running_sk, ["codex"])[0]
            return self.steerAgent(cur_eng, stage_names.get(running_sk, running_sk), running_sk, clean_msg)

        # 默认 auto：对正在运行的军师/主指挥不中断，无损挂载到下一棒（与 TUI Alt+Enter 语义一致）
        next_map = {"strategist": "commander", "commander": "worker", "worker": "worker"}
        target_sk = next_map.get(running_sk, "worker")
        target_eng = self.window.slots.get(target_sk, ["codex"])[0]
        target_label = stage_names.get(target_sk, target_sk)
        eng_label = eng_names.get(target_eng, target_eng)
        queued = INBOX.queue_stage_steer(target_sk, f"【船长实时纠偏】{clean_msg}")
        self.window.status_left.setText(f"已无损挂载纠偏，将在下一棒「{target_label}」生效：{clean_msg[:52]}")
        self.window.record_event(f"挂载下一棒纠偏 → {target_label}：{clean_msg[:80]}", "info", target_sk)
        self.publish()
        return json.dumps({
            "ok": True,
            "mode": "next_stage_steer",
            "stageKey": target_sk,
            "engine": target_eng,
            "steerId": queued["id"] if queued else "",
            "detail": f"已无损挂载给下一棒「{target_label}（{eng_label}）」，不中断当前阶段",
        }, ensure_ascii=False)

    @pyqtSlot(str, str, str, str, result=str)
    def steerAgent(self, engine, role, stage_key, message):
        """Route a user @Agent correction with 3-tier lossless steering."""
        clean_msg = (message or "").strip()
        if not clean_msg:
            return json.dumps({"ok": False, "error": "请在 @Agent 后面写明要修改的问题"}, ensure_ascii=False)
        role_map = {
            "架构规划": "strategist",
            "视觉设计": "strategist",
            "军师": "strategist",
            "视觉审校": "commander",
            "测试挑错": "commander",
            "主指挥": "commander",
            "代码实现": "worker",
            "执行者": "worker",
        }
        stage_order = {"strategist": 0, "commander": 1, "worker": 2}
        sk = (stage_key or "").strip().lower()
        if sk not in stage_order:
            sk = role_map.get((role or "").strip(), "worker")
        eng = (engine or "").strip().lower()
        if eng not in ("claude", "gemini", "codex", "agy", "pi"):
            eng = self.window.slots.get(sk, ["codex"])[0]
        eng_names = {"claude": "Claude", "gemini": "Gemini", "codex": "Codex", "agy": "AGY", "pi": "Pi"}
        stage_names = {"strategist": "军师", "commander": "主指挥", "worker": "执行者"}
        eng_label = eng_names.get(eng, eng or "Agent")
        role_label = (role or "").strip() or stage_names.get(sk, sk)

        if self.demo:
            ok = self.submit(f"@{eng_label}（{role_label}）修正：{clean_msg}", "standard")
            return json.dumps({
                "ok": ok,
                "mode": "demo",
                "stageKey": sk,
                "engine": eng,
                "detail": f"演示模式已将修正要求发给 @{eng_label}（{role_label}）",
            }, ensure_ascii=False)

        if self.window.cwd.resolve() != self.window.engine_cwd.resolve():
            return json.dumps({"ok": False, "error": "当前为查看模式，请切回执行项目后再 @Agent 纠偏"}, ensure_ascii=False)
        if self.window._pending:
            pending = dict(INBOX.pending_gate or {})
            if pending.get("kind") == "waypoint":
                self.window._gate_answer("e", f"【船长对 @{eng_label}（{role_label}）的航点纠偏】{clean_msg}")
                self.window.status_left.setText(f"已将航点修改意见交回 @{eng_label} 重跑")
                self.publish()
                return json.dumps({
                    "ok": True,
                    "mode": "waypoint_retry",
                    "stageKey": pending.get("stage_key") or sk,
                    "engine": eng,
                    "detail": f"已将修改意见直接交回当前航点的 @{eng_label} 原地重跑",
                }, ensure_ascii=False)
            return json.dumps({"ok": False, "error": "当前有高危审批门禁，请先处理审批后再纠偏"}, ensure_ascii=False)

        if sk == "worker" and eng != "codex":
            self.window.set_allow_uncontained_worker(True)
        self.window.select_engine(sk, eng)

        is_running = bool(self.window._running or INBOX.busy())
        worker_card = self.window.lanes.cards.get("worker")
        has_runtime_db = (self.window.cwd / ".nexus" / "product" / "runtime.db").is_file()

        # L1 热注入：正在运行的 Codex 执行者原地热生效（runtime.db 仅记录审计，不再误拦）
        can_live_steer = (
            is_running
            and sk == "worker"
            and eng == "codex"
            and worker_card is not None
            and worker_card.view.status == "running"
            and worker_card.view.engine == "codex"
        )
        if can_live_steer and INBOX.steer(clean_msg):
            if has_runtime_db:
                self.window.record_event(f"产品运行时热纠偏 @{eng_label}：{clean_msg[:80]}", "info", "worker")
            else:
                self.window.record_event(f"热纠偏 @{eng_label}：{clean_msg[:80]}", "info", "worker")
            self.window.status_left.setText(f"已实时向运行中的 @{eng_label} 发送纠偏：{clean_msg[:60]}")
            self.publish()
            return json.dumps({
                "ok": True,
                "mode": "live_steer",
                "stageKey": sk,
                "engine": eng,
                "detail": f"已实时将问题发给运行中的 @{eng_label}（不断进程原地修正）",
            }, ensure_ascii=False)

        if is_running:
            running_sk = self._active_stage_key()
            running_idx = stage_order.get(running_sk, -1)
            target_idx = stage_order[sk]
            steer_note = f"【船长对 @{eng_label}（{role_label}）的定向纠偏】{clean_msg}"

            # L2 下一棒无损注入：目标阶段尚未开始，挂载纠偏而不打断当前上游阶段
            if running_idx >= 0 and target_idx > running_idx:
                queued = INBOX.queue_stage_steer(sk, steer_note)
                self.window.status_left.setText(
                    f"已无损挂载纠偏给后续「{stage_names[sk]}（{eng_label}）」：{clean_msg[:48]}"
                )
                self.window.record_event(
                    f"挂载后续阶段纠偏 → {stage_names[sk]}({eng_label})：{clean_msg[:80]}",
                    "info",
                    sk,
                )
                self.publish()
                return json.dumps({
                    "ok": True,
                    "mode": "next_stage_steer",
                    "stageKey": sk,
                    "engine": eng,
                    "steerId": queued["id"] if queued else "",
                    "detail": f"已无损挂载给后续阶段 @{eng_label}（{role_label}），不打断当前执行",
                }, ensure_ascii=False)

            # L3 原阶段热重启：保留当前 run_id 与上游产物，从目标棒原地重启并注入纠偏
            active_run = self._active_run_id()
            run_state_file = (
                self.window.cwd / ".nexus" / "runs" / active_run / "state.json"
                if active_run else None
            )
            if active_run and run_state_file is not None and run_state_file.is_file():
                stage_num = target_idx + 1
                queued = INBOX.queue_stage_steer(sk, steer_note)
                self.window._interrupt()
                ok = self.window._submit(f"/resume {active_run} --stage {stage_num}")
                self.window.status_left.setText(
                    f"已保留上游产物，正从第 {stage_num} 棒 @{eng_label}（{role_label}）带纠偏重跑…"
                )
                self.window.record_event(
                    f"无损原棒重跑 {active_run} 第 {stage_num} 棒 ({eng_label})：{clean_msg[:72]}",
                    "info",
                    sk,
                )
                self.publish()
                return json.dumps({
                    "ok": ok,
                    "mode": "stage_restart_steer",
                    "stageKey": sk,
                    "engine": eng,
                    "runId": active_run,
                    "stageNum": stage_num,
                    "steerId": queued["id"] if queued else "",
                    "detail": f"已保留上游产物，从第 {stage_num} 棒 @{eng_label}（{role_label}）带纠偏原地重跑",
                }, ensure_ascii=False)

            # 兜底：尚无落盘 run_id（刚提交未建目录）时才退回全量重启
            targeted_prompt = (
                f"【船长定向纠偏 @{eng_label}（{role_label} / 阶段:{stage_names.get(sk, sk)}）】\n"
                "用户明确指出当前方向存在以下问题。请以此纠偏为最高优先级直接修正，严格守住无关文件边界、不回退已确认保护项，并附可复核验证结果：\n"
                f"{clean_msg}"
            )
            self.window._interrupt()
            ok = self.window._submit(targeted_prompt)
            self.window.status_left.setText(f"已中止偏航任务，正将问题定向发给 @{eng_label}（{role_label}）修改…")
            self.publish()
            return json.dumps({
                "ok": ok,
                "mode": "interrupt_and_redirect",
                "stageKey": sk,
                "engine": eng,
                "detail": f"已立刻中止偏航进程，并将问题发给 @{eng_label}（{role_label}）按新要求重跑",
            }, ensure_ascii=False)

        targeted_prompt = (
            f"【船长定向纠偏 @{eng_label}（{role_label} / 阶段:{stage_names.get(sk, sk)}）】\n"
            "用户明确指出当前方向存在以下问题。请以此纠偏为最高优先级直接修正，严格守住无关文件边界、不回退已确认保护项，并附可复核验证结果：\n"
            f"{clean_msg}"
        )
        ok = self.window._submit(targeted_prompt)
        self.window.status_left.setText(f"已把问题定向发给 @{eng_label}（{role_label}）修改")
        self.publish()
        return json.dumps({
            "ok": ok,
            "mode": "direct_dispatch",
            "stageKey": sk,
            "engine": eng,
            "detail": f"已将问题直接发给 @{eng_label}（{role_label}）开始修改",
        }, ensure_ascii=False)
