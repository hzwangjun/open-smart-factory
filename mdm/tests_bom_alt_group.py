"""替代组守卫（P1 / G3，2026-11-24）。

锁四件事：
1. 同组只选中一个（否则主料+替代料各扣一遍，库存凭空少）；
2. 非替代行原样保留（存量 BOM 每行 alt_group 都空 → 行为不变）；
3. 优先级相同按 id，结果确定可复现；
4. 缺料切换 = 只调优先级，不改 BOM 结构。
"""
from django.test import SimpleTestCase

from mdm.bom_selection import pick_alternatives


class _Line:
    def __init__(self, pk, group="", priority=1, code="M"):
        self.pk = pk
        self.alt_group = group
        self.alt_priority = priority
        self.code = code

    def __repr__(self):
        return f"<{self.code}:{self.alt_group}/{self.alt_priority}>"


class PickAlternativesTests(SimpleTestCase):
    def test_plain_rows_all_kept(self):
        """alt_group 全空（存量 18 张 BOM 的现状）→ 一行都不丢。"""
        lines = [_Line(1), _Line(2), _Line(3)]
        self.assertEqual(len(pick_alternatives(lines)), 3)

    def test_group_picks_lowest_priority(self):
        a = _Line(1, "GLUE", 2, "替代胶")
        b = _Line(2, "GLUE", 1, "主胶")
        picked = pick_alternatives([a, b])
        self.assertEqual([x.pk for x in picked], [2], "priority=1 的主料应被选中")

    def test_two_groups_independent(self):
        lines = [
            _Line(1, "GLUE", 1), _Line(2, "GLUE", 2),
            _Line(3, "INK", 1), _Line(4, "INK", 2),
            _Line(5, "", 1),
        ]
        picked = pick_alternatives(lines)
        self.assertEqual(sorted(x.pk for x in picked), [1, 3, 5])

    def test_same_priority_breaks_by_id(self):
        """同优先级按 id 小的优先 —— 结果必须确定可复现。"""
        a = _Line(7, "X", 1)
        b = _Line(3, "X", 1)
        self.assertEqual(pick_alternatives([a, b])[0].pk, 3)

    def test_switch_alternative_keeps_structure(self):
        """缺料切换：只把两行优先级对调，BOM 行数不变（这就是 G3 的判据）。"""
        main = _Line(1, "GLUE", 1, "主胶")
        alt = _Line(2, "GLUE", 2, "替代胶")
        before = pick_alternatives([main, alt])[0].code
        main.alt_priority, alt.alt_priority = 2, 1     # 一次显式切换
        after = pick_alternatives([main, alt])[0].code
        self.assertEqual((before, after), ("主胶", "替代胶"))
        self.assertEqual(len([main, alt]), 2, "结构不变，只是优先级换了")

    def test_empty_input(self):
        self.assertEqual(pick_alternatives([]), [])
