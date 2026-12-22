from unittest import TestCase

import pytest

from colette.solver import (
    Pair,
    Person,
    RoundConfig,
    Solution,
    find_optimal_pairs,
    solve_round,
)


def test_find_optimal_pairs_reports_optimality():
    # cheapest to pair person 0 with 1 (cross-pair weight 0)
    cost, pairs, optimal = find_optimal_pairs(2, {(0, 0): 50, (0, 1): 0, (1, 1): 50})
    assert optimal is True
    assert (0, 1) in pairs
    assert cost == 0


def test_find_optimal_pairs_accepts_max_seconds():
    weights = {(i, j): (0 if i != j else 50) for i in range(4) for j in range(i, 4)}
    cost, pairs, optimal = find_optimal_pairs(4, weights, max_seconds=5)
    assert len(pairs) == 2  # everyone paired
    assert optimal is True


def test_solve_round_returns_valid_pairing_when_time_limited(monkeypatch):
    """Regression for a hard round (like round 59 of a long-running roulette).

    The matching is a MIP the solver can't always prove optimal in time. When
    it hits its limit and returns a feasible-but-not-proven-optimal solution we
    must still get a complete, valid pairing flagged non-optimal — never hang or
    raise. Simulated by making the optimiser report FEASIBLE after solving.
    """
    import mip

    real_optimize = mip.Model.optimize

    def time_limited(self, *args, **kwargs):
        real_optimize(self, *args, **kwargs)  # really solve (sets variables)
        return mip.OptimizationStatus.FEASIBLE  # but pretend time ran out

    monkeypatch.setattr(mip.Model, "optimize", time_limited)

    people = {
        name: Person(name, f"Org{i % 2}", True, f"{name}@example.com")
        for i, name in enumerate(["A", "B", "C", "D", "E", "F"])
    }
    config = RoundConfig(number=1, people=people)

    solution = solve_round(config, previous_rounds=[])

    assert solution.optimal is False
    # every active person is still covered exactly once
    covered = set()
    for pair in solution.pairs:
        covered.add(pair.primary.name)
        covered.add(pair.secondary.name)
    assert covered == set(people)
    assert len(solution.pairs) == 3


class TestSolver(TestCase):
    def test_solve_round(self):
        # Create a RoundConfig object with some test data
        people = {
            "Alice": Person("Alice", "Org1", True, "blag@example.com"),
            "Bob": Person("Bob", "Org2", True, "blag@example.com"),
            "Charlie": Person("Charlie", "Org1", True, "blag@example.com"),
            "Dave": Person("Dave", "Org2", True, "blag@example.com"),
        }

        previous_rounds = [
            Solution(
                0,
                1,
                frozenset(
                    {
                        Pair(people["Alice"], people["Bob"]),
                        Pair(people["Charlie"], people["Dave"]),
                    }
                ),
                caviats={},
            ),
            Solution(
                0,
                2,
                frozenset(
                    {
                        Pair(people["Alice"], people["Charlie"]),
                        Pair(people["Bob"], people["Dave"]),
                    }
                ),
                caviats={},
            ),
        ]

        overrides = {}
        config = RoundConfig(
            number=3,
            people=people,
            overrides=overrides,
        )

        # Call the solve_round function and check the output
        solution = solve_round(config, previous_rounds=previous_rounds)
        self.assertIsInstance(solution, Solution)
        self.assertEqual(len(solution.pairs), 2)
        self.assertEqual(solution.cost, 0)
        self.assertIn({people["Alice"], people["Dave"]}, solution)
        self.assertIn({people["Bob"], people["Charlie"]}, solution)

        # Alice should be secondary
        alice_pair = next(pair for pair in solution.pairs if people["Alice"] in pair)
        self.assertEqual(alice_pair.secondary, people["Alice"])
        self.assertNotEqual(alice_pair.primary, people["Alice"])


# --------------------------------------------------------------------------- #
# which pairs get chosen
# --------------------------------------------------------------------------- #
def _people(**organisations):
    return {
        name: Person(name, org, True, f"{name}@example.com")
        for name, org in organisations.items()
    }


def _previous(people, *rounds):
    """Solutions for each of ``rounds``, oldest first: lists of (primary, secondary)."""
    return [
        Solution(
            cost=0,
            round=n,
            pairs=frozenset(Pair(people[a], people[b]) for a, b in pairs),
            caviats={},
        )
        for n, pairs in enumerate(rounds, start=1)
    ]


def _solve(people, toml="", previous=()):
    previous = _previous(people, *previous)
    config = RoundConfig.loads(f"number = {len(previous) + 1}\n{toml}", people)
    return solve_round(config, previous_rounds=previous)


def _chosen(solution):
    """The pairs, ignoring roles; someone sitting out is on their own."""
    return {
        frozenset({pair.primary.name, pair.secondary.name}) for pair in solution.pairs
    }


def _sets(*pairs):
    return {frozenset(pair) for pair in pairs}


def _override(a, b, weight):
    return f'[[override]]\npair = ["{a}", "{b}"]\nweight = {weight}\n'


def test_odd_number_leaves_exactly_one_person_out():
    solution = _solve(_people(A="1", B="2", C="3", D="4", E="5"))
    assert sorted(map(len, _chosen(solution))) == [1, 2, 2]
    assert set().union(*_chosen(solution)) == set("ABCDE")
    assert solution.cost == pytest.approx(50)


@pytest.mark.parametrize("name", ["A", "B", "C"])
def test_self_override_chooses_who_sits_out(name):
    solution = _solve(_people(A="1", B="2", C="3"), _override(name, name, -900))
    assert frozenset(name) in _chosen(solution)


@pytest.mark.parametrize("partner", ["B", "C", "D"])
def test_negative_override_forces_a_pair(partner):
    people = _people(A="1", B="2", C="3", D="4")
    solution = _solve(people, _override("A", partner, -1_000_000))
    assert frozenset({"A", partner}) in _chosen(solution)


def test_positive_overrides_keep_people_apart():
    toml = _override("A", "B", 1_000_000) + _override("A", "C", 1_000_000)
    solution = _solve(_people(A="1", B="2", C="3", D="4"), toml)
    assert _chosen(solution) == _sets("AD", "BC")


def test_avoids_pairing_within_an_organisation():
    solution = _solve(_people(A="1", B="1", C="2", D="2"))
    assert not _chosen(solution) & _sets("AB", "CD")


def test_prefers_same_organisation_to_repeating_last_round():
    people = _people(A="1", B="1", C="2", D="2")
    previous = [[("A", "C"), ("B", "D")], [("A", "D"), ("B", "C")]]
    solution = _solve(people, previous=previous)
    assert _chosen(solution) == _sets("AB", "CD")
    assert all("same organisation" in c[0] for c in solution.caviats.values())


def test_prefers_the_older_of_two_repeats():
    people = _people(A="1", B="2", C="3", D="4")
    # every pairing has been used, and A with B longest ago
    previous = [
        [("A", "B"), ("C", "D")],
        [("A", "C"), ("B", "D")],
        [("A", "D"), ("B", "C")],
    ]
    toml = "cost_of_pairing_previous_partner_n = 2\n"
    assert _chosen(_solve(people, toml, previous)) == _sets("AB", "CD")


def test_removed_and_inactive_people_are_left_out():
    people = _people(A="1", B="2", C="3", D="4")
    people["D"] = Person("D", "4", False, "")
    solution = _solve(people, '[[remove]]\nname = "C"\n')
    assert _chosen(solution) == _sets("AB")


@pytest.mark.parametrize("last", [("A", "B"), ("B", "A")])
def test_roles_swap_from_round_to_round(last):
    people = _people(A="1", B="2")
    # forced together again, so that only the roles are in question
    solution = _solve(people, _override("A", "B", -10_000_000), [[last]])
    (pair,) = solution.pairs
    assert (pair.primary.name, pair.secondary.name) == last[::-1]
