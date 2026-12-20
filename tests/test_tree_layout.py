from datetime import datetime, timedelta

from threadline.core import Commit, TreeMetrics, group_by_day, layout_tree


def mk(h, parents, day, minute=0, subject="s"):
    return Commit(h, tuple(parents), "Ada", "a@x", datetime(2026, 12, 1) + timedelta(days=day, minutes=minute), subject)


def sample():
    # day 0: a ; day 1: b, c ; day 2: d (merge of c and a) ; day 3: 14 commits (wraps into rows)
    cs = [mk("a", [], 0), mk("b", ["a"], 1, 1), mk("c", ["b"], 1, 2), mk("d", ["c", "a"], 2)]
    prev = "d"
    for i in range(14):
        h = f"x{i}"
        cs.append(mk(h, [prev], 3, i)); prev = h
    return cs


def test_every_commit_has_a_block_and_blocks_never_overlap():
    cs = sample()
    lay = layout_tree(group_by_day(cs))
    assert set(lay.blocks) == {c.hash for c in cs}
    rects = list(lay.blocks.values()) + [d.card for d in lay.days]
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            apart = a.right <= b.x or b.right <= a.x or a.bottom <= b.y or b.bottom <= a.y
            assert apart, (a, b)


def test_newest_day_on_top_and_wide_days_wrap():
    cs = sample()
    lay = layout_tree(group_by_day(cs))
    assert lay.days[0].group.day > lay.days[-1].group.day
    assert [d.card.y for d in lay.days] == sorted(d.card.y for d in lay.days)
    big = lay.days[0]                              # 14 commits, 6 per row -> 3 rows
    assert len({r.y for _, r in big.blocks}) == 3
    assert lay.width >= max(r.right for r in lay.blocks.values())
    assert lay.height >= max(r.bottom for r in lay.blocks.values())


def test_links_cross_days_only_and_flag_merges():
    lay = layout_tree(group_by_day(sample()))
    pairs = {(l.child, l.parent): l.is_merge for l in lay.links}
    assert pairs[("d", "c")] is False and pairs[("d", "a")] is True
    assert ("c", "b") not in pairs                 # same day: grouped by the card, no extra line


def test_empty_history():
    lay = layout_tree([])
    assert lay.days == [] and lay.height > 0
