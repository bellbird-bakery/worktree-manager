"""Tests for `wt stop-all`: machine-wide container shutdown that keeps worktrees and volumes."""

from __future__ import annotations

import pytest

from worktree_manager import commands
from worktree_manager.docker_ops import DockerError
from worktree_manager.registry import Registry, WorktreeEntry, WorktreePorts


def _entry(path, feature_name, index):
    return WorktreeEntry(
        path=str(path),
        compose_project_name=f'wt-{feature_name}',
        ports=WorktreePorts(web=8000 + index * 10, db=5432 + index * 10, redis=6379),
        feature_name=feature_name,
        index=index,
    )


def _worktree_dir(tmp_path, name, compose=True):
    d = tmp_path / name
    d.mkdir()
    if compose:
        (d / commands.COMPOSE_FILE).write_text('services: {}\n')
    return d


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Two projects: proj-a has two worktrees, proj-b one. Records compose_down/prune calls."""
    a1 = _worktree_dir(tmp_path, 'a1')
    a2 = _worktree_dir(tmp_path, 'a2')
    b1 = _worktree_dir(tmp_path, 'b1')
    main_a = _worktree_dir(tmp_path, 'proj-a')
    main_b = _worktree_dir(tmp_path, 'proj-b')
    registry = Registry(
        main_repo_path=str(main_a),
        projects={
            str(main_a): [_entry(a1, 'a1', 1), _entry(a2, 'a2', 2)],
            str(main_b): [_entry(b1, 'b1', 3)],
        },
    )
    calls = {'down': [], 'prune': []}

    def fake_down(path, project_name, volumes=False):
        calls['down'].append((path, project_name, volumes))

    def fake_run(cmd, check=False, **kwargs):
        calls['prune'].append(cmd)

    monkeypatch.setattr(commands, 'is_docker_running', lambda: True)
    monkeypatch.setattr(commands, 'read_registry', lambda main_repo_path=None: registry)
    monkeypatch.setattr(commands, 'compose_down', fake_down)
    monkeypatch.setattr(commands.subprocess, 'run', fake_run)

    # Anything touching git or registry writes would be a bug here.
    def forbidden(*a, **k):
        raise AssertionError('stop-all must not touch git or the registry')

    for name in ('remove_worktree', 'locked_registry', 'commit_all', '_emit_cd_target'):
        monkeypatch.setattr(commands, name, forbidden)

    return {'registry': registry, 'calls': calls, 'paths': {'a1': a1, 'a2': a2, 'b1': b1, 'main_a': main_a}}


def test_stops_every_worktree_across_projects_keeping_volumes(env):
    assert commands.stop_all_cmd(assume_yes=True) == 0
    downs = env['calls']['down']
    assert sorted(p for _, p, _ in downs) == ['wt-a1', 'wt-a2', 'wt-b1']
    assert all(volumes is False for _, _, volumes in downs)
    assert env['calls']['prune'] == []


def test_include_main_also_stops_main_checkouts(env):
    assert commands.stop_all_cmd(include_main=True, assume_yes=True) == 0
    projects = {p for _, p, _ in env['calls']['down']}
    assert {'proj-a', 'proj-b'} <= projects


def test_missing_path_and_missing_compose_file_are_skipped(env, tmp_path):
    reg = env['registry']
    reg.projects[str(env['paths']['main_a'])].append(_entry(tmp_path / 'gone', 'gone', 4))
    no_compose = _worktree_dir(tmp_path, 'nocompose', compose=False)
    reg.projects[str(env['paths']['main_a'])].append(_entry(no_compose, 'nocompose', 5))

    assert commands.stop_all_cmd(assume_yes=True) == 0
    projects = {p for _, p, _ in env['calls']['down']}
    assert 'wt-gone' not in projects
    assert 'wt-nocompose' not in projects
    assert len(projects) == 3


def test_one_failure_does_not_stop_the_rest(env, monkeypatch):
    seen = []

    def flaky_down(path, project_name, volumes=False):
        seen.append(project_name)
        if project_name == 'wt-a1':
            raise DockerError('boom')

    monkeypatch.setattr(commands, 'compose_down', flaky_down)
    assert commands.stop_all_cmd(assume_yes=True) == 1
    assert sorted(seen) == ['wt-a1', 'wt-a2', 'wt-b1']


def test_prune_runs_only_with_flag_and_never_prunes_volumes(env):
    assert commands.stop_all_cmd(prune=True, assume_yes=True) == 0
    pruned = env['calls']['prune']
    assert pruned == [list(c) for c in commands.PRUNE_COMMANDS]
    assert not any('volume' in cmd for cmd in pruned)


def test_docker_not_running_is_a_clean_noop(env, monkeypatch):
    monkeypatch.setattr(commands, 'is_docker_running', lambda: False)
    assert commands.stop_all_cmd(prune=True, assume_yes=True) == 0
    assert env['calls']['down'] == []
    assert env['calls']['prune'] == []
