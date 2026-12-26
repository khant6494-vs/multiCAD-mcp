"""Tests for the line edit operations, with stand-ins for the CAD objects."""

import copy
from unittest.mock import MagicMock, patch

import pytest

from mcp_tools.shorthand import parse_entity_ops_input
from mcp_tools.tools import edit_ops
from mcp_tools.tools.entities import ENTITY_DISPATCH


class Line:
    ObjectName = "AcDbLine"

    def __init__(self, handle, start, end, hits=()):
        self.Handle, self.StartPoint, self.EndPoint = handle, start, end
        self.hits, self.deleted, self.made = hits, False, []

    def IntersectWith(self, other, mode):
        return [v for x, y in self.hits for v in (x, y, 0.0)]

    def Copy(self):
        new = copy.copy(self)
        new.Handle = "NEW"
        self.made.append(new)
        return new

    def Delete(self):
        self.deleted = True


def apply(shorthand, line):
    spec = parse_entity_ops_input(shorthand)[0]
    adapter, doc = MagicMock(), MagicMock()
    adapter._to_variant_array.side_effect = tuple
    doc.HandleToObject.side_effect = lambda h: line if h == "A1" else MagicMock()
    with patch.object(edit_ops, "_doc", return_value=(adapter, doc)):
        return ENTITY_DISPATCH[spec["action"]][0](spec)


def line(*hits):
    return Line("A1", (0.0, 0.0, 0.0), (10.0, 0.0, 0.0), hits)


def test_trim_removes_middle_piece():
    ent = line((3, 0), (7, 0))
    assert apply("trim|A1|B2,C3|5,0", ent)["handles"] == ["A1", "NEW"]
    assert ent.EndPoint == pytest.approx((3, 0, 0))
    assert ent.made[0].StartPoint == pytest.approx((7, 0, 0))


def test_trim_without_crossing_changes_nothing():
    ent = line()
    assert not apply("trim|A1|B2|5,0", ent)["success"]
    assert ent.EndPoint == (10.0, 0.0, 0.0) and not ent.deleted


def test_extend_moves_the_end_that_reaches_the_boundary():
    ent = line((15, 0))
    assert apply("extend|A1|B2", ent)["success"]
    assert ent.EndPoint == pytest.approx((15, 0, 0))


def test_break_at_start_shortens_line():
    ent = line()
    assert apply("break|A1|0,0|4,0", ent)["success"]
    assert ent.StartPoint == pytest.approx((4, 0, 0)) and not ent.made
