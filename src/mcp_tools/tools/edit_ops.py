"""Geometric edit operations for manage_entities: trim, extend, break, offset, info, command.

trim/extend/break work on LINE entities (cutting/boundary objects can be any curve).
For other entity types use `command` to drive the CAD command line directly.
"""

import logging
from typing import Any, Dict, List, Tuple

from mcp_tools.decorators import get_current_adapter
from mcp_tools.helpers import parse_handles

logger = logging.getLogger(__name__)

# AcExtendOption values for IntersectWith
_EXTEND_NONE = 0
_EXTEND_THIS = 1


def _doc():
    adapter = get_current_adapter()
    return adapter, adapter._get_document("edit_ops")


def _pt(value: Any) -> Tuple[float, float]:
    parts = str(value).split(",")
    return float(parts[0]), float(parts[1])


def _xy(var: Any) -> Tuple[float, float]:
    v = list(var)
    return float(v[0]), float(v[1])


def _intersections(ent: Any, other: Any, mode: int) -> List[Tuple[float, float]]:
    raw = ent.IntersectWith(other, mode)
    pts = list(raw) if raw else []
    return [(pts[i], pts[i + 1]) for i in range(0, len(pts) - 2, 3)]


def _line(doc: Any, handle: str) -> Any:
    ent = doc.HandleToObject(handle)
    if ent.ObjectName != "AcDbLine":
        raise ValueError(f"{handle} is {ent.ObjectName}; only lines are supported (use `command` for others)")
    return ent


def _param(a, b, p) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    return ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2


def _at(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _set(adapter, ent, attr: str, p) -> None:
    setattr(ent, attr, adapter._to_variant_array((p[0], p[1], 0.0)))


def _remove_span(adapter, ent, a, b, t0: float, t1: float) -> Dict[str, Any]:
    """Remove the part of line a-b between params t0<t1 (clamped to 0..1)."""
    eps = 1e-9
    t0, t1 = max(0.0, t0), min(1.0, t1)
    if t1 - t0 < eps:
        return {"success": False, "error": "Nothing to remove"}
    if t0 <= eps and t1 >= 1 - eps:
        ent.Delete()
        return {"success": True, "detail": "Whole line removed"}
    if t0 <= eps:
        _set(adapter, ent, "StartPoint", _at(a, b, t1))
        return {"success": True, "handles": [ent.Handle], "detail": "Start shortened"}
    if t1 >= 1 - eps:
        _set(adapter, ent, "EndPoint", _at(a, b, t0))
        return {"success": True, "handles": [ent.Handle], "detail": "End shortened"}
    new = ent.Copy()
    _set(adapter, ent, "EndPoint", _at(a, b, t0))
    _set(adapter, new, "StartPoint", _at(a, b, t1))
    return {"success": True, "handles": [ent.Handle, new.Handle], "detail": "Split into two lines"}


def trim(spec: Dict[str, Any]) -> Dict[str, Any]:
    """trim|line_handle|cutting_handles|pick_x,pick_y — removes the piece of the line containing the pick point."""
    adapter, doc = _doc()
    ent = _line(doc, spec["handle"])
    a, b = _xy(ent.StartPoint), _xy(ent.EndPoint)
    ts = [0.0, 1.0]
    for h in parse_handles(spec["cutters"]):
        for p in _intersections(ent, doc.HandleToObject(h), _EXTEND_NONE):
            t = _param(a, b, p)
            if 0 < t < 1:
                ts.append(t)
    ts = sorted(set(round(t, 9) for t in ts))
    if len(ts) == 2:
        return {"success": False, "error": "Cutting edges do not cross the line"}
    tp = _param(a, b, _pt(spec["pick"]))
    for t0, t1 in zip(ts, ts[1:]):
        if t0 <= tp <= t1:
            res = _remove_span(adapter, ent, a, b, t0, t1)
            adapter.refresh_view()
            return res
    return {"success": False, "error": "Pick point is not on the line"}


def extend(spec: Dict[str, Any]) -> Dict[str, Any]:
    """extend|line_handle|boundary_handle|near_x,near_y — extends the line end nearest the point to the boundary."""
    adapter, doc = _doc()
    ent = _line(doc, spec["handle"])
    a, b = _xy(ent.StartPoint), _xy(ent.EndPoint)
    pts = _intersections(ent, doc.HandleToObject(spec["boundary"]), _EXTEND_THIS)
    if not pts:
        return {"success": False, "error": "Line extension does not meet the boundary"}
    if spec.get("near"):
        n = _pt(spec["near"])
        use_end = (n[0] - b[0]) ** 2 + (n[1] - b[1]) ** 2 < (n[0] - a[0]) ** 2 + (n[1] - a[1]) ** 2
    else:
        use_end = any(_param(a, b, p) > 1 for p in pts)
    side = [p for p in pts if (_param(a, b, p) > 1 if use_end else _param(a, b, p) < 0)]
    if not side:
        return {"success": False, "error": "Boundary is not beyond that end"}
    ref = b if use_end else a
    target = min(side, key=lambda p: (p[0] - ref[0]) ** 2 + (p[1] - ref[1]) ** 2)
    _set(adapter, ent, "EndPoint" if use_end else "StartPoint", target)
    adapter.refresh_view()
    return {"success": True, "handles": [ent.Handle], "detail": f"Extended to {target[0]:.2f},{target[1]:.2f}"}


def break_line(spec: Dict[str, Any]) -> Dict[str, Any]:
    """break|line_handle|x1,y1|x2,y2 — removes the part of the line between the two points."""
    adapter, doc = _doc()
    ent = _line(doc, spec["handle"])
    a, b = _xy(ent.StartPoint), _xy(ent.EndPoint)
    t1, t2 = sorted((_param(a, b, _pt(spec["p1"])), _param(a, b, _pt(spec["p2"]))))
    res = _remove_span(adapter, ent, a, b, t1, t2)
    adapter.refresh_view()
    return res


def offset(spec: Dict[str, Any]) -> Dict[str, Any]:
    """offset|handle|distance — offset copy (sign picks the side), works for lines, arcs, circles, polylines."""
    adapter, doc = _doc()
    ent = doc.HandleToObject(spec["handle"])
    created = ent.Offset(float(spec["dist"]))
    handles = [o.Handle for o in created] if created else []
    adapter.refresh_view()
    return {"success": bool(handles), "handles": handles, "detail": f"Offset {spec['dist']}"}


def info(spec: Dict[str, Any]) -> Dict[str, Any]:
    """info|handles — type, layer and key geometry of entities."""
    _, doc = _doc()
    out = []
    for h in parse_handles(spec["handles"]):
        ent = doc.HandleToObject(h)
        d = {"handle": h, "type": ent.ObjectName, "layer": ent.Layer}
        for attr in ("StartPoint", "EndPoint", "Center", "InsertionPoint"):
            try:
                d[attr] = [round(v, 3) for v in list(getattr(ent, attr))[:2]]
            except Exception:
                pass
        for attr in ("Radius", "StartAngle", "EndAngle", "TextString", "Length"):
            try:
                d[attr] = getattr(ent, attr)
            except Exception:
                pass
        out.append(d)
    return {"success": True, "count": len(out), "entities": out}


def command(spec: Dict[str, Any]) -> Dict[str, Any]:
    """command|text — send raw text to the CAD command line. Write \\n for Enter; a final Enter is added."""
    adapter, doc = _doc()
    text = str(spec["text"]).replace("\\n", "\n")
    if not text.endswith("\n"):
        text += "\n"
    doc.SendCommand(text)
    adapter.refresh_view()
    return {"success": True, "detail": f"Sent: {spec['text']}"}


def _self_test() -> None:
    # shortcut: only the pure geometry helpers are tested here; COM paths need a live CAD session
    a, b = (0.0, 0.0), (10.0, 0.0)
    assert abs(_param(a, b, (2.5, 3)) - 0.25) < 1e-9
    assert _at(a, b, 0.5) == (5.0, 0.0)
    assert _pt("3, 4") == (3.0, 4.0)


if __name__ == "__main__":
    _self_test()
    print("edit_ops self-test ok")
