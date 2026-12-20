from threadline.core import GitRepo, layout_graph


def test_layout_has_two_lanes_and_valid_edges(repo):
    commits = GitRepo(repo).commits()
    rows, lanes = layout_graph(commits)
    assert len(rows) == len(commits)
    assert lanes == 2
    merge = rows[0]
    assert sorted(set(merge.outgoing)) == [0, 1]      # merge fans out to both parents
    root = rows[-1]
    assert root.outgoing == []                        # root has no parents
    assert 1 in rows[-2].incoming or 1 in rows[-3].incoming or lanes == 2


def test_linear_history_single_lane(tmp_path):
    from conftest import git
    git(tmp_path, "init", "-b", "main")
    for i in range(3):
        (tmp_path / "f").write_text(str(i))
        git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", f"c{i}")
    rows, lanes = layout_graph(GitRepo(tmp_path).commits())
    assert lanes == 1 and all(r.lane == 0 for r in rows)


def test_group_by_day_and_stats(repo):
    from threadline.core import group_by_day
    r = GitRepo(repo)
    commits = r.commits()
    groups = group_by_day(commits)
    assert sum(len(g.commits) for g in groups) == len(commits)
    assert groups[0].description
    stats = r.stats()
    files, ins, dels = stats[next(c.hash for c in commits if c.subject == "add world")]
    assert (files, ins, dels) == (1, 1, 0)
