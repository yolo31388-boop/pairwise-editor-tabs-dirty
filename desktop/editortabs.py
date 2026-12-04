"""多标签编辑器：脏标记、实例隔离与关闭确认。

六个被报告的行为缺陷，以及对应的修复：

1. 脏标记按内容比对（不是"编辑过就置脏"，改回原文应自动变干净）；
2. 保存后按标记清除圆点（保存成功即与磁盘一致）；
3. 切换按实例隔离（每个标签持有自己的内容，不按路径共享缓冲区）；
4. 同文件按单实例聚焦（重复打开同一路径只聚焦已有标签，不建第二个实例）；
5. 关闭按逐个确认（含"关闭全部"，未保存标签绝不静默丢弃）；
6. 恢复按草稿保留（关掉的未保存内容写入草稿，重开时恢复）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    """把任意内容归一化成文本，None 视为空。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _fingerprint(content: Any) -> str:
    return hashlib.sha256(_text(content).encode("utf-8")).hexdigest()


@dataclass
class Tab:
    """一个标签实例。内容属于实例本身，绝不按路径共享。"""

    tab_id: str
    path: str = ""
    content: str = ""
    saved_content: str = ""
    visible: bool = True
    dirty: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self.content = _text(self.content)
        self.saved_content = _text(self.saved_content)
        # 脏状态永远由内容推导，构造时传入的 dirty 不可信。
        self.recompute_dirty()

    def recompute_dirty(self) -> bool:
        self.dirty = self.content != self.saved_content
        return self.dirty


@dataclass
class EditorState:
    tabs: List[Tab] = field(default_factory=list)
    active_tab_id: Optional[str] = None
    drafts: Dict[str, str] = field(default_factory=dict)

    def tab(self, tab_id: Any) -> Optional[Tab]:
        for tab in self.tabs:
            if tab.tab_id == tab_id:
                return tab
        return None

    def next_id(self) -> str:
        used = {t.tab_id for t in self.tabs}
        n = len(used) + 1
        while f"tab-{n}" in used:
            n += 1
        return f"tab-{n}"

    def ensure_active(self) -> Optional[Tab]:
        active = self.tab(self.active_tab_id)
        if active is None:
            active = self.tabs[0] if self.tabs else None
            self.active_tab_id = active.tab_id if active else None
        return active


# ---------------------------------------------------------------------------
# 输入适配：任何入口都先得到确定的状态，绝不因意外入参崩溃
# ---------------------------------------------------------------------------


def _tab_from(raw: Any, index: int = 0) -> Tab:
    if isinstance(raw, Tab):
        return raw
    if isinstance(raw, dict):
        saved = raw.get("saved_content", raw.get("original", raw.get("content")))
        return Tab(
            tab_id=_text(raw.get("tab_id", f"tab-{index + 1}")),
            path=_text(raw.get("path", "")),
            content=_text(raw.get("content")),
            saved_content=_text(saved),
        )
    if hasattr(raw, "content"):
        return Tab(
            tab_id=_text(getattr(raw, "tab_id", f"tab-{index + 1}")),
            path=_text(getattr(raw, "path", "")),
            content=_text(getattr(raw, "content", "")),
            saved_content=_text(getattr(raw, "saved_content", getattr(raw, "content", ""))),
        )
    # 标量：当成单个标签的内容，基线为空。
    return Tab(
        tab_id=f"tab-{index + 1}",
        path="",
        content=_text(raw),
        saved_content="",
    )


def _coerce_state(value: Any) -> EditorState:
    """尽量把任意输入解释成 EditorState；无法识别时返回空状态。"""
    if isinstance(value, EditorState):
        return value
    if isinstance(value, Tab):
        return EditorState(tabs=[value], active_tab_id=value.tab_id)
    if isinstance(value, dict):
        raw_tabs = value.get("tabs")
        if raw_tabs is None and ("path" in value or "content" in value):
            raw_tabs = [value]
        tabs = (
            [_tab_from(raw, i) for i, raw in enumerate(raw_tabs)]
            if isinstance(raw_tabs, (list, tuple))
            else []
        )
        state = EditorState(
            tabs=tabs,
            active_tab_id=value.get("active_tab_id"),
            drafts={_text(k): _text(v) for k, v in (value.get("drafts") or {}).items()},
        )
        state.ensure_active()
        return state
    if isinstance(value, (list, tuple)):
        state = EditorState(tabs=[_tab_from(raw, i) for i, raw in enumerate(value)])
        state.ensure_active()
        return state
    return EditorState()


# ---------------------------------------------------------------------------
# 1. 脏标记按内容比对
# ---------------------------------------------------------------------------


def etb_dirty_compare(*args) -> bool:
    """按内容比对计算脏标记，而非按"是否编辑过"。

    接受 (content, saved_content)、单个 Tab/dict/对象，或任意标量。
    内容相同即为干净；把内容改回原文也会重新变干净。
    """
    if len(args) == 0:
        return False
    if len(args) >= 2:
        return _text(args[0]) != _text(args[1])

    target = args[0]
    if isinstance(target, Tab):
        target.recompute_dirty()
        return target.dirty
    if isinstance(target, dict):
        saved = target.get("saved_content", target.get("original", target.get("content")))
        return _text(target.get("content")) != _text(saved)
    if hasattr(target, "content"):
        saved = getattr(target, "saved_content", getattr(target, "content", ""))
        return _text(target.content) != _text(saved)
    # 裸内容：与空基线比较。
    return _text(target) != ""


# ---------------------------------------------------------------------------
# 2. 保存后按标记清除
# ---------------------------------------------------------------------------


def etb_save_clear(*args) -> Tab:
    """保存成功后更新基线并按内容重算，圆点随之消失。

    接受 (tab, saved_content=None)，或单个 Tab/dict/标量。
    """
    if not args:
        tab = Tab(tab_id="tab-1")
    elif isinstance(args[0], Tab):
        tab = args[0]
    else:
        tab = _tab_from(args[0])

    if len(args) >= 2 and args[1] is not None:
        tab.saved_content = _text(args[1])
    else:
        # 没有显式给出磁盘内容时，保存后的内容就是磁盘内容。
        tab.saved_content = tab.content

    tab.dirty = False          # 先无条件复位，再按内容推导，避免残留圆点。
    tab.recompute_dirty()
    return tab


# ---------------------------------------------------------------------------
# 3. 切换按实例隔离
# ---------------------------------------------------------------------------


def etb_instance_isolate(*args):
    """切换标签只改变可见/活动实例，内容互不覆盖。

    接受 (state, tab_id[, new_content])。new_content 只写进目标标签，
    其它标签（包括之前编辑过的）保持各自的内容实例。
    """
    if not args:
        return Tab(tab_id="tab-1")

    state = _coerce_state(args[0])

    if len(args) == 1:
        # 单个标签：返回它的独立实例副本，证明切换不会共享缓冲区。
        tab = state.ensure_active()
        return tab if tab is not None else Tab(tab_id="tab-1")

    tab_id = args[1]
    target = state.tab(tab_id)
    if target is None:
        target = state.ensure_active()
    if target is None:
        target = Tab(tab_id=state.next_id())
        state.tabs.append(target)

    if len(args) >= 3:
        target.content = _text(args[2])
        target.recompute_dirty()

    state.active_tab_id = target.tab_id
    return target


# ---------------------------------------------------------------------------
# 4. 同文件按单实例聚焦
# ---------------------------------------------------------------------------


def etb_samefile_focus(*args) -> Tuple[Tab, bool]:
    """同一路径只允许一个实例；再次打开聚焦已有标签。

    接受 (state, path[, content])。若已有同路径标签，直接聚焦并返回
    (tab, False)，不把新内容灌进去而破坏其未保存修改。若该路径存在草稿，
    新建的标签用草稿内容恢复并标记为脏。
    """
    # 解析入参
    if not args:
        state, path, content = EditorState(), "", None
    elif isinstance(args[0], EditorState) or isinstance(args[0], dict):
        state = _coerce_state(args[0])
        path = _text(args[1]) if len(args) >= 2 else ""
        content = args[2] if len(args) >= 3 else None
        if len(args) < 2 and state.active_tab_id is not None:
            tab = state.ensure_active()
            if tab is not None:
                return tab, False
    else:
        # 单参：把参数当作路径（标量也行）。
        state = EditorState()
        path = _text(args[0])
        content = args[1] if len(args) >= 2 else None

    for tab in state.tabs:
        if tab.visible and tab.path == path:
            state.active_tab_id = tab.tab_id
            return tab, False

    disk = _text(content)
    if path in state.drafts:
        # 恢复草稿：草稿与磁盘版本不同，因此是脏的。
        tab = Tab(tab_id=state.next_id(), path=path,
                  content=state.drafts[path], saved_content=disk)
    else:
        tab = Tab(tab_id=state.next_id(), path=path,
                  content=disk, saved_content=disk)

    state.tabs.append(tab)
    state.active_tab_id = tab.tab_id
    return tab, True


# ---------------------------------------------------------------------------
# 5. 关闭按逐个确认
# ---------------------------------------------------------------------------


def _default_confirm(tab: Tab) -> bool:
    """没有 UI 时的默认策略：干净标签可关，脏标签保留（需要显式同意）。"""
    return not tab.recompute_dirty()


def etb_close_confirm(*args) -> dict:
    """逐个确认关闭标签；拒绝者保持打开，其修改原样保留。

    接受 (state, tab_ids=None, confirm=None)。tab_ids 缺省表示全部标签
    （对应"关闭全部"快捷键）。confirm 为 Callable[[Tab], bool]。
    返回 {"closed": [...], "kept": [...], "skipped_dirty": [...]}。
    """
    if not args or not isinstance(args[0], EditorState) and not isinstance(args[0], (dict, Tab, list, tuple)):
        state = EditorState()
        tab_ids = None
        confirm = _default_confirm
    else:
        state = _coerce_state(args[0])
        tab_ids = args[1] if len(args) >= 2 and args[1] is not None else None
        confirm = args[2] if len(args) >= 3 and callable(args[2]) else _default_confirm

    if tab_ids is None:
        targets = list(state.tabs)
    else:
        ids = {tab_ids} if isinstance(tab_ids, (str, int)) else set(tab_ids)
        targets = [t for t in state.tabs if t.tab_id in ids]

    closed: List[str] = []
    kept: List[str] = []
    skipped_dirty: List[str] = []

    # 逐个处理，前一个的决定不会影响后一个。
    for tab in targets:
        tab.recompute_dirty()
        if tab.dirty:
            if not confirm(tab):
                kept.append(tab.tab_id)
                skipped_dirty.append(tab.tab_id)
                continue
            # 用户同意关闭，但内容仍留作草稿，可恢复。
            state.drafts[tab.path] = tab.content
        if tab in state.tabs:
            state.tabs.remove(tab)
        tab.visible = False
        closed.append(tab.tab_id)

    state.ensure_active()
    return {"closed": closed, "kept": kept, "skipped_dirty": skipped_dirty}


# ---------------------------------------------------------------------------
# 6. 恢复按草稿保留
# ---------------------------------------------------------------------------


def etb_draft_keep(*args) -> dict:
    """未保存内容按草稿保留，重开时可恢复。

    接受 (state, path, draft_content=None, disk_content="")。
    - 给出 draft_content：写入草稿；
    - 未给出：若存在草稿则新建标签恢复（标记为脏），返回 restored=True。
    """
    if not args:
        return {"tab": None, "draft": None, "restored": False}

    if isinstance(args[0], EditorState) or isinstance(args[0], (dict, Tab, list, tuple)):
        state = _coerce_state(args[0])
        path = _text(args[1]) if len(args) >= 2 else ""
        draft = args[2] if len(args) >= 3 else None
        disk = args[3] if len(args) >= 4 else ""
    else:
        # 单参视为路径查询。
        state = EditorState()
        path = _text(args[0])
        draft = args[1] if len(args) >= 2 else None
        disk = args[2] if len(args) >= 3 else ""

    if draft is not None:
        state.drafts[path] = _text(draft)
        return {"tab": None, "draft": state.drafts[path], "restored": False}

    if path not in state.drafts:
        return {"tab": None, "draft": None, "restored": False}

    existing = next((t for t in state.tabs if t.visible and t.path == path), None)
    if existing is not None:
        # 已有实例：聚焦即可，绝不覆盖它的修改。
        state.active_tab_id = existing.tab_id
        return {"tab": existing, "draft": state.drafts[path], "restored": False}

    tab = Tab(tab_id=state.next_id(), path=path,
              content=state.drafts[path], saved_content=_text(disk))
    state.tabs.append(tab)
    state.active_tab_id = tab.tab_id
    return {"tab": tab, "draft": state.drafts[path], "restored": True}


# ---------------------------------------------------------------------------
# 整体流程与审计
# ---------------------------------------------------------------------------


def load_editortabs(*args) -> EditorState:
    """从 dict / JSON 文本加载状态；无法识别的输入都得到空状态。"""
    if not args:
        return EditorState()
    data = args[0]
    if isinstance(data, EditorState):
        return data
    if isinstance(data, str) and data.lstrip().startswith("{"):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            return EditorState()
    return _coerce_state(data)


def build_editortabs(*args) -> EditorState:
    """由打开文件列表构建标签；同一路径只保留一个实例。"""
    state = EditorState()
    open_files: Any = args[0] if args else []
    initial: Any = args[1] if len(args) >= 2 else None

    if isinstance(open_files, (str, int)):      # 单个路径而不是列表
        open_files = [open_files]
    if not isinstance(open_files, Iterable):
        open_files = []

    for item in open_files:
        if isinstance(item, Tab):
            state.tabs.append(item)
            state.active_tab_id = item.tab_id
            continue
        if isinstance(item, dict):
            path = _text(item.get("path"))
            content = item.get("content")
        else:
            path, content = _text(item), None
        etb_samefile_focus(state, path, content)

    if initial is not None:
        tab, _ = etb_samefile_focus(state, _text(initial))
        state.active_tab_id = tab.tab_id

    state.ensure_active()
    return state


def render_editortabs(*args) -> List[dict]:
    """渲染标签条；圆点每次都由内容实时比对，不会显示陈旧脏标记。"""
    state = _coerce_state(args[0]) if args else EditorState()
    rows = []
    for tab in state.tabs:
        tab.recompute_dirty()
        rows.append({
            "tab_id": tab.tab_id,
            "path": tab.path,
            "title": f"{tab.path}{' ●' if tab.dirty else ''}",
            "dirty": tab.dirty,
            "active": tab.tab_id == state.active_tab_id,
        })
    return rows


def validate_editortabs(*args) -> Tuple[bool, List[str]]:
    """校验不变量：脏标记与内容一致、同路径单实例、活动标签存在。"""
    state = _coerce_state(args[0]) if args else EditorState()
    errors: List[str] = []

    seen = set()
    for tab in state.tabs:
        if tab.tab_id in seen:
            errors.append(f"重复 tab_id: {tab.tab_id}")
        seen.add(tab.tab_id)
        if tab.dirty != (tab.content != tab.saved_content):
            errors.append(f"脏标记与内容不一致: {tab.tab_id}")

    paths = [t.path for t in state.tabs if t.visible]
    for path in sorted({p for p in paths if paths.count(p) > 1}):
        errors.append(f"同一文件存在多个实例: {path}")

    if state.tabs and state.active_tab_id not in {t.tab_id for t in state.tabs}:
        errors.append(f"活动标签不存在: {state.active_tab_id}")

    return (not errors, errors)


def metrics_editortabs(*args) -> dict:
    """统计标签、脏标签、重复路径与草稿数量（不修改状态）。"""
    state = _coerce_state(args[0]) if args else EditorState()
    dirty = [t for t in state.tabs if t.content != t.saved_content]
    paths = [t.path for t in state.tabs if t.visible]
    return {
        "tabs": len(state.tabs),
        "dirty_tabs": len(dirty),
        "clean_tabs": len(state.tabs) - len(dirty),
        "duplicate_paths": sum(1 for p in set(paths) if paths.count(p) > 1),
        "drafts": len(state.drafts),
        "active_tab_id": state.active_tab_id,
        "fingerprints": {t.tab_id: _fingerprint(t.content) for t in state.tabs},
    }


def audit_editortabs(*args) -> dict:
    """校验 + 指标 + 渲染的审计报告。"""
    state = _coerce_state(args[0]) if args else EditorState()
    ok, errors = validate_editortabs(state)
    return {
        "ok": ok,
        "errors": errors,
        "metrics": metrics_editortabs(state),
        "tabs": render_editortabs(state),
    }


def fallback_editortabs(*args) -> dict:
    """失败路径的降级：返回一个可见、安全的状态，绝不静默丢弃内容。"""
    try:
        state = _coerce_state(args[0]) if args else EditorState()
        ok, errors = validate_editortabs(state)
        if ok:
            return {"status": "ok", "state": state, "errors": []}
        return {"status": "degraded", "state": state, "errors": errors}
    except Exception as exc:  # 降级路径自身必须不抛异常
        return {"status": "degraded", "state": EditorState(),
                "errors": [f"{type(exc).__name__}: {exc}"]}


def determinism_editortabs(*args) -> dict:
    """同一输入重复执行结果一致（用于排除按路径缓存的竞态）。"""
    state = _coerce_state(args[0]) if args else EditorState()
    snapshots = [audit_editortabs(state) for _ in range(3)]
    return {
        "deterministic": all(s == snapshots[0] for s in snapshots),
        "snapshot": snapshots[0],
    }


def replay_editortabs(*args) -> dict:
    """按事件序列回放整条交互链路，覆盖报告中的六类场景。

    事件示例：{"op":"open","path":"a.txt","content":"..."}、
    {"op":"edit","tab_id":"tab-1","content":"..."}、
    {"op":"save","tab_id":"tab-1"}、{"op":"close_all","allow":false}。
    """
    state = _coerce_state(args[0]) if args else EditorState()
    events: Any = args[1] if len(args) >= 2 else []
    if not isinstance(events, Iterable) or isinstance(events, (str, bytes)):
        events = []
    trail: List[dict] = []

    for event in events:
        if not isinstance(event, dict):
            trail.append({"ignored": True})
            continue
        op = event.get("op")

        if op == "open":
            tab, created = etb_samefile_focus(
                state, event.get("path", ""), event.get("content")
            )
            trail.append({"op": op, "tab_id": tab.tab_id, "created": created})
        elif op in ("switch", "edit"):
            tab_id = event.get("tab_id")
            target = state.tab(tab_id)
            if target is None:
                trail.append({"op": op, "missing": _text(tab_id)})
                continue
            if op == "edit":
                etb_instance_isolate(state, target.tab_id, event.get("content", ""))
            else:
                state.active_tab_id = target.tab_id
            trail.append({"op": op, "tab_id": target.tab_id,
                          "content": target.content, "dirty": target.dirty})
        elif op == "save":
            target = state.tab(event.get("tab_id"))
            if target is None:
                trail.append({"op": op, "missing": _text(event.get("tab_id"))})
                continue
            tab = etb_save_clear(target)
            trail.append({"op": op, "tab_id": tab.tab_id, "dirty": tab.dirty})
        elif op in ("close", "close_all"):
            allow = bool(event.get("allow", False))
            ids = [event.get("tab_id")] if op == "close" else None
            result = etb_close_confirm(state, ids, lambda _t, a=allow: a)
            trail.append({"op": op, **result})
        elif op == "draft":
            result = etb_draft_keep(
                state, event.get("path", ""),
                event.get("content"), event.get("disk_content", ""),
            )
            trail.append({"op": op, "has_draft": result["draft"] is not None,
                          "restored": result["restored"]})
        else:
            trail.append({"op": _text(op), "ignored": True})

    return {"events": trail, "final": audit_editortabs(state)}
