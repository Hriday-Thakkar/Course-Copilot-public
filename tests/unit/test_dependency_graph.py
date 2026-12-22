"""Ordering and cycle detection for agent upstream declarations (pure graph)."""

import pytest

from app.core.dependency_graph import DependencyCycleError, dependency_closure


def closure(root, edges, installed=None):
    """`edges` maps an agent to the upstreams it lists; all of them installed
    unless `installed` says otherwise."""
    if installed is None:
        installed = set(edges) | {u for ups in edges.values() for u in ups} | {root}
    return dependency_closure(root, edges, installed)


def test_agent_without_upstreams_has_an_empty_closure():
    assert closure("a", {}) == []
    assert closure("a", {"a": []}) == []


def test_chain_is_ordered_leaf_first():
    edges = {"c": ["b"], "b": ["a"]}
    assert closure("c", edges) == ["a", "b"]
    assert closure("b", edges) == ["a"]


def test_root_is_not_in_its_own_closure():
    assert "c" not in closure("c", {"c": ["b"], "b": ["a"]})


def test_diamond_lists_the_shared_base_once_and_before_its_dependents():
    edges = {"d": ["b", "c"], "b": ["a"], "c": ["a"]}
    order = closure("d", edges)
    assert sorted(order) == ["a", "b", "c"]
    assert order[0] == "a"
    assert order.index("a") < order.index("b")
    assert order.index("a") < order.index("c")


def test_every_agent_comes_after_all_of_its_upstreams():
    edges = {
        "root": ["m1", "m2", "base"],
        "m1": ["base", "x"],
        "m2": ["x", "y"],
        "x": ["base"],
    }
    order = closure("root", edges)
    assert sorted(order) == ["base", "m1", "m2", "x", "y"]
    for agent, ups in edges.items():
        for up in ups:
            if agent != "root":
                assert order.index(up) < order.index(agent)


def test_independent_agents_come_out_in_sorted_order():
    assert closure("root", {"root": ["z", "a", "m"]}) == ["a", "m", "z"]


def test_agents_not_reachable_from_the_root_are_ignored():
    edges = {"c": ["b"], "b": ["a"], "other": ["c"]}
    assert closure("b", edges) == ["a"]


def test_deep_chain_does_not_hit_the_recursion_limit():
    depth = 300
    edges = {f"a{i}": [f"a{i - 1}"] for i in range(1, depth)}
    order = closure(f"a{depth - 1}", edges)
    assert order == [f"a{i}" for i in range(depth - 1)]


def test_uninstalled_upstream_is_skipped_not_an_error():
    edges = {"b": ["ghost", "a"]}
    assert dependency_closure("b", edges, installed={"a", "b"}) == ["a"]
    # ...including one the installed upstream itself lists
    edges = {"b": ["a"], "a": ["ghost"]}
    assert dependency_closure("b", edges, installed={"a", "b"}) == ["a"]


def test_duplicated_upstream_id_is_not_a_cycle_or_a_stall():
    assert closure("b", {"b": ["a", "a", "a"]}) == ["a"]


def test_unregistered_root_still_counts_when_a_registered_agent_lists_it():
    # root "r" is not in `installed`, but x -> r must not be dropped
    edges = {"r": ["x"], "x": ["r"]}
    with pytest.raises(DependencyCycleError, match=r"r -> x -> r"):
        dependency_closure("r", edges, installed={"x"})


def test_self_dependency_is_a_cycle():
    with pytest.raises(DependencyCycleError, match="dependency cycle: a -> a"):
        closure("a", {"a": ["a"]})


def test_two_agent_cycle_is_reported():
    with pytest.raises(DependencyCycleError, match="dependency cycle: a -> b -> a"):
        closure("a", {"a": ["b"], "b": ["a"]})


def test_longer_cycle_is_reported():
    edges = {"a": ["b"], "b": ["c"], "c": ["d"], "d": ["b"]}
    with pytest.raises(
        DependencyCycleError, match="dependency cycle: b -> c -> d -> b"
    ):
        closure("a", edges)


def test_agent_that_only_depends_on_a_cycle_reports_just_the_cycle():
    # a -> b -> c -> b: `a` is not part of the cycle and is left out of the message
    edges = {"a": ["b"], "b": ["c"], "c": ["b"]}
    with pytest.raises(DependencyCycleError) as excinfo:
        closure("a", edges)
    assert str(excinfo.value) == "dependency cycle: b -> c -> b"


def test_cycle_message_is_deterministic():
    edges = {"root": ["z", "y"], "z": ["y"], "y": ["z"]}
    messages = {
        _message(lambda: closure("root", edges)),
        _message(lambda: closure("root", {k: list(v) for k, v in edges.items()})),
    }
    assert messages == {"dependency cycle: y -> z -> y"}


def test_cycle_in_a_branch_the_root_reaches_is_rejected_even_with_other_valid_branches():
    edges = {"root": ["ok", "bad1"], "ok": [], "bad1": ["bad2"], "bad2": ["bad1"]}
    with pytest.raises(DependencyCycleError, match="bad1 -> bad2 -> bad1"):
        closure("root", edges)


def test_cycle_that_is_not_reachable_from_the_root_is_ignored():
    edges = {"root": ["a"], "a": [], "x": ["y"], "y": ["x"]}
    assert closure("root", edges) == ["a"]


def test_cycle_error_is_a_value_error():
    assert issubclass(DependencyCycleError, ValueError)


def _message(fn) -> str:
    with pytest.raises(DependencyCycleError) as excinfo:
        fn()
    return str(excinfo.value)
