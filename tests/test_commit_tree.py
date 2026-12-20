"""Commit Tree layout: pure geometry, tested without git."""
from datetime import datetime, timedelta

from threadline.core import Commit, layout_commit_tree

T0 = datetime(2026, 1, 1, 12, 0)


def mk(h, parents=(), minute=0):
    return Commit(hash=h, parents=tuple(parents), author="Ada", email="ada@example.com",
                  date=T0 + timedelta(minutes=minute), subject=h)


def kinds(tree):
    return {(e.child, e.parent): e.kind for e in tree.edges}


def test_empty_history():
    tree = layout_commit_tree([])
    assert tree.nodes == {} and tree.edges == [] and tree.oldest is None


def test_linear_history_starts_with_the_oldest_commit_at_the_top():
    commits = [mk("c", ["b"], 2), mk("b", ["a"], 1), mk("a", [], 0)]     # git order: newest first
    tree = layout_commit_tree(commits)
    assert [tree.nodes[h].row for h in "abc"] == [0, 1, 2]
    assert {n.col for n in tree.nodes.values()} == {0}
    assert tree.oldest == "a" and tree.nodes["a"].is_root
    assert set(kinds(tree).values()) == {"continue"}
    assert tree.nodes["a"].rect.y < tree.nodes["b"].rect.y < tree.nodes["c"].rect.y


def test_fork_and_merge_are_one_connected_graph():
    #   a - b - c ------- m      main:    a b c m
    #        \          /        feature: d e
    #         d ------ e
    commits = [mk("m", ["c", "e"], 5), mk("e", ["d"], 4), mk("d", ["b"], 3),
               mk("c", ["b"], 2), mk("b", ["a"], 1), mk("a", [], 0)]
    tree = layout_commit_tree(commits, head="m")
    assert [tree.nodes[h].col for h in "abcm"] == [0, 0, 0, 0]          # mainline stays in column 0
    assert [tree.nodes[h].col for h in "de"] == [1, 1]
    assert kinds(tree) == {("b", "a"): "continue", ("c", "b"): "continue", ("d", "b"): "fork",
                           ("e", "d"): "continue", ("m", "c"): "continue", ("m", "e"): "merge"}
    assert tree.nodes["m"].row > tree.nodes["e"].row > tree.nodes["d"].row > tree.nodes["b"].row
    # every edge goes downwards, nothing is left unconnected
    assert all(e.y2 > e.y1 for e in tree.edges)
    connected = {e.child for e in tree.edges} | {e.parent for e in tree.edges}
    assert connected == set(tree.nodes)


def test_columns_are_reused_after_a_branch_is_over():
    commits = [mk("y", ["e"], 9), mk("f", ["e"], 8), mk("e", ["d"], 7), mk("d", ["c"], 6),
               mk("c", ["b"], 5), mk("b", ["a"], 4), mk("x", ["a"], 3), mk("a", [], 0)]
    tree = layout_commit_tree(commits, head="f")
    assert tree.columns == 2
    assert tree.nodes["x"].col == tree.nodes["y"].col == 1


def test_no_two_nodes_overlap():
    commits = [mk("m", ["c", "e"], 5), mk("e", ["d"], 4), mk("d", ["b"], 3),
               mk("c", ["b"], 2), mk("b", ["a"], 1), mk("a", [], 0), mk("z", [], 1)]
    tree = layout_commit_tree(commits, head="m")
    spots = [(n.row, n.col) for n in tree.nodes.values()]
    assert len(spots) == len(set(spots))


def test_truncated_history_is_marked_not_hidden():
    commits = [mk("c", ["b"], 2), mk("b", ["a"], 1)]                      # "a" was not loaded
    tree = layout_commit_tree(commits)
    assert tree.nodes["b"].is_cut and not tree.nodes["b"].is_root
    assert tree.nodes["b"].row == 0 and tree.oldest == "b"


def test_merging_a_commit_from_the_middle_of_a_branch_falls_back_to_a_far_edge():
    commits = [mk("c", ["b"], 3), mk("x", ["a", "b"], 2), mk("b", ["a"], 1), mk("a", [], 0)]
    tree = layout_commit_tree(commits, head="c")
    assert kinds(tree)[("x", "b")] == "far"
    assert kinds(tree)[("x", "a")] == "fork"


def _line(n, refs_on=()):
    """n commits c0..c{n-1}, oldest first; returns them newest first like git log."""
    cs = [Commit(hash=f"c{i}", parents=(f"c{i-1}",) if i else (), author="Ada", email="a@x",
                 date=T0 + timedelta(minutes=i), subject=f"c{i}",
                 refs=("main",) if i in refs_on else ()) for i in range(n)]
    return list(reversed(cs))


def test_simplify_folds_a_plain_stretch_into_one_node():
    tree = layout_commit_tree(_line(10), simplify=True)
    assert sorted(tree.nodes) == ["c0", "c8", "c9"]            # root, folded c1..c8 (key = newest), tip
    run = tree.nodes["c8"].run
    assert [c.hash for c in run] == [f"c{i}" for i in range(1, 9)]
    assert tree.nodes["c8"].commit.subject == "8 commits"
    assert {(e.parent, e.child) for e in tree.edges} == {("c0", "c8"), ("c8", "c9")}


def test_expanded_runs_and_short_runs_stay_open():
    assert len(layout_commit_tree(_line(10), simplify=True, expanded={"c8"}).nodes) == 10
    assert len(layout_commit_tree(_line(4), simplify=True).nodes) == 4       # run of 2: not worth folding


def test_branch_names_and_forks_are_never_folded():
    tree = layout_commit_tree(_line(10, refs_on=(5,)), simplify=True)
    assert "c5" in tree.nodes and not tree.nodes["c5"].run
    fork = [mk("m", ["c", "e"], 5), mk("e", ["d"], 4), mk("d", ["b"], 3),
            mk("c", ["b"], 2), mk("b", ["a"], 1), mk("a", [], 0)]
    assert set(layout_commit_tree(fork, simplify=True).nodes) == set("abcdem")   # nothing is long enough
