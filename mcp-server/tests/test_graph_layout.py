from learning_core.graph_layout import order_layers_barycenter, topological_layers, transitive_reduction


def test_longest_layers_include_isolates_and_collapse_cycles():
    ids = ["end", "b", "isolated", "a", "start"]
    edges = [("start", "a"), ("a", "b"), ("b", "a"), ("b", "end"), ("ignored", "end")]
    expected = {"start": 0, "a": 1, "b": 1, "end": 2, "isolated": 0}
    assert topological_layers(ids, edges) == expected
    assert list(topological_layers(reversed(ids), reversed(edges)).items()) == sorted(expected.items())


def test_transitive_reduction_handles_multiple_routes_and_induced_scope():
    ids = {"a", "b", "c", "d", "e", "isolated"}
    edges = [("a", "d"), ("a", "b"), ("a", "c"), ("b", "d"), ("c", "d"),
             ("d", "e"), ("a", "e"), ("b", "e"), ("a", "b"), ("e", "outside")]
    assert transitive_reduction(ids, edges) == (
        [("a", "b"), ("a", "c"), ("b", "d"), ("c", "d"), ("d", "e")],
        {("a", "d"), ("a", "e"), ("b", "e")},
    )
    assert transitive_reduction({"a", "d"}, edges) == ([("a", "d")], set())


def test_cycles_do_not_make_direct_edges_redundant_by_looping_to_source():
    assert transitive_reduction("abc", [("a", "b"), ("b", "a"), ("a", "c")]) == (
        [("a", "b"), ("a", "c"), ("b", "a")], set(),
    )


def test_scc_cycle_entry_edges_and_self_loops_are_safe():
    # Regression for H1: s->a, s->b into cycle a<->b must NOT drop both entry edges;
    # self-loops are stripped, while genuine cross-SCC transitive edge s->c IS reduced.
    reduced, transitive = transitive_reduction(
        {"s", "a", "b", "c"},
        [("s", "a"), ("s", "b"), ("a", "b"), ("b", "a"), ("a", "c"), ("s", "c"), ("a", "a")],
    )
    assert ("s", "a") in reduced and ("s", "b") in reduced
    assert ("s", "c") in transitive and ("s", "c") not in reduced
    assert ("a", "a") not in reduced and ("a", "a") not in transitive
    assert topological_layers(["a"], [("a", "a")]) == {"a": 0}


def test_barycenter_removes_crossing_with_deterministic_ties():
    ids = ["y", "d", "b", "x", "a", "c"]
    edges = [("a", "y"), ("b", "x"), ("c", "x")]
    layers = topological_layers(ids, edges)
    expected = {"a": 0, "b": 1, "c": 2, "d": 3, "y": 0, "x": 1}
    assert order_layers_barycenter(ids, layers, edges) == expected
    assert order_layers_barycenter(reversed(ids), layers, reversed(edges)) == expected
    assert order_layers_barycenter(ids, layers, edges, sweeps=0)["x"] == 0
