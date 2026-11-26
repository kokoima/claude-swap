"""Scenarios for the decision engine shared by check, auto and watch.

The engine lives inside the claude-swap script as the ENGINE_PY heredoc;
these tests load it from there, so they always exercise the shipped code.
Run with:  python3 -m unittest discover tests
"""
import os
import re
import tempfile
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "claude-swap")


def load_engine(leave="98"):
    """The engine with LEAVE pinned, so a local override does not leak in."""
    with open(SCRIPT) as f:
        src = f.read()
    m = re.search(r"read -r -d '' ENGINE_PY <<'PYEOF'[^\n]*\n(.*?)\nPYEOF\n", src, re.S)
    if not m:
        raise AssertionError("ENGINE_PY block not found in claude-swap")
    ns = {}
    with mock.patch.dict(os.environ, {"CLAUDE_SWAP_LEAVE": leave}):
        exec(m.group(1), ns)
    return ns


E = load_engine()
E100 = load_engine("100")
H = 3600
NOW = 1_800_000_000  # any fixed instant; every time below is relative to it


def acct(n, u5=0, u7=0, r5=None, r7=None, plan_end=None, **kw):
    row = {"n": n, "label": f"acc{n}", "u5": u5, "u7": u7, "r5": r5, "r7": r7,
           "plan_end": plan_end, "free": False, "disabled": False,
           "error": None, "rate_limited": False, "resets": 0,
           "resets_ends": None, "reset_cooldown": None}
    row.update(kw)
    return row


def today(over=None):
    """The real accounts on Wed 30 Sep 22:00, overridable per account.

    #3's plan ends Fri 11:06 (37 h) long before its weekly renewal; #8 renews
    Sat 06:00 and its plan ends at 07:56; #1 and #8 are spent; #4/#6 free.
    """
    rows = {
        1: acct(1, u5=0, u7=100, r7=NOW + 72 * H, resets=None),
        2: acct(2, u5=2, u7=2, r5=NOW + 1.8 * H, r7=NOW + 154 * H),
        3: acct(3, u5=78, u7=21, r5=NOW + 3.7 * H, r7=NOW + 139 * H,
                plan_end=NOW + 37 * H),
        4: acct(4, u5=None, u7=None, free=True),
        5: acct(5, u5=0, u7=92, r7=NOW + 62 * H, plan_end=NOW + 313 * H),
        6: acct(6, u5=None, u7=None, free=True),
        7: acct(7, u5=None, u7=None, disabled=True),
        8: acct(8, u5=0, u7=100, r7=NOW + 56 * H, plan_end=NOW + 58 * H),
    }
    for n, fields in (over or {}).items():
        rows[n].update(fields)
    return list(rows.values())


def decide(rows, active, state=None, auto_reset=False, now=NOW, model=None):
    return E["decide"](rows, active, now, state or {}, auto_reset, model)


LONG_AGO = {"last_switch": NOW - 10 * H}


class Ranking(unittest.TestCase):
    def test_soonest_expiry_first_and_plan_end_counts(self):
        # #3's quota dies with its plan (37 h), before #5's renewal (62 h)
        usable = [r["n"] for r in E["rank"](today(), NOW) if not E["blocked"](r)]
        self.assertEqual(usable, [3, 5, 2])

    def test_free_and_disabled_accounts_are_left_out(self):
        ranked = [r["n"] for r in E["rank"](today(), NOW)]
        self.assertNotIn(4, ranked)
        self.assertNotIn(6, ranked)
        self.assertNotIn(7, ranked)

    def test_reset_holder_goes_before_plain_accounts(self):
        rows = today({2: {"resets": 1, "resets_ends": NOW + 500 * H}})
        usable = [r["n"] for r in E["rank"](rows, NOW) if not E["blocked"](r)]
        self.assertEqual(usable, [2, 3, 5])

    def test_last_day_quota_goes_before_reset_holders(self):
        rows = today({2: {"resets": 1, "resets_ends": NOW + 500 * H},
                        3: {"plan_end": NOW + 20 * H}})
        usable = [r["n"] for r in E["rank"](rows, NOW) if not E["blocked"](r)]
        self.assertEqual(usable, [3, 2, 5])

    def test_account_without_open_week_goes_last(self):
        rows = today({2: {"u5": 0, "u7": 0, "r5": None, "r7": None},
                        5: {"r7": NOW + 200 * H, "plan_end": None}})
        usable = [r["n"] for r in E["rank"](rows, NOW) if not E["blocked"](r)]
        self.assertEqual(usable[-1], 2)


class Leaving(unittest.TestCase):
    def test_stays_on_the_top_account(self):
        self.assertEqual(decide(today(), 3, LONG_AGO)["action"], "stay")

    def test_leaves_when_5h_reaches_98(self):
        d = decide(today({3: {"u5": 98}}), 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_leaves_when_7d_reaches_98(self):
        d = decide(today({3: {"u7": 98}}), 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_stays_at_97(self):
        self.assertEqual(decide(today({3: {"u5": 97}}), 3, LONG_AGO)["action"], "stay")

    def test_leaves_a_rate_limited_account(self):
        d = decide(today({3: {"rate_limited": True}}), 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_leaving_ignores_the_dwell_time(self):
        d = decide(today({3: {"u5": 99}}), 3, {"last_switch": NOW - 60})
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_target_needs_room_on_5h(self):
        rows = today({3: {"u5": 99}, 5: {"u5": 85}})
        d = decide(rows, 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 2))

    def test_without_room_anywhere_takes_the_least_loaded(self):
        rows = today({3: {"u5": 99}, 5: {"u5": 85}, 2: {"u5": 90}})
        d = decide(rows, 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 2))

    def test_leaves_an_account_whose_plan_ended(self):
        d = decide(today({3: {"free": True}}), 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_probe_error_on_active_stays_and_retries(self):
        d = decide(today({3: {"error": "URLError", "u5": None, "u7": None}}),
                   3, LONG_AGO)
        self.assertEqual(d["action"], "stay")
        self.assertEqual(d["wake"], NOW + 300)


class Returning(unittest.TestCase):
    def test_returns_when_higher_priority_has_room_again(self):
        # #3 hit its 5h, the watch went to #5; #3's 5h window has now reset
        rows = today({3: {"u5": 0, "r5": None}})
        d = decide(rows, 5, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_no_return_to_an_account_without_room(self):
        self.assertEqual(decide(today({3: {"u5": 85}}), 5, LONG_AGO)["action"], "stay")

    def test_no_return_within_the_dwell_time(self):
        last = NOW - 5 * 60
        d = decide(today({3: {"u5": 0}}), 5, {"last_switch": last})
        self.assertEqual(d["action"], "stay")
        self.assertEqual(d["wake"], last + E["MIN_DWELL"])

    def test_manual_choice_is_respected(self):
        d = decide(today({3: {"u5": 0}}), 2, {**LONG_AGO, "manual": True})
        self.assertEqual(d["action"], "stay")

    def test_manual_choice_ends_when_that_account_is_blocked(self):
        rows = today({3: {"u5": 0}, 2: {"u5": 99}})
        d = decide(rows, 2, {**LONG_AGO, "manual": True})
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_jumps_to_an_account_for_its_last_hours(self):
        # Sat 06:05: #8 renewed at 06:00 and its plan ends at 07:56;
        # #3's plan ended on Friday
        now = NOW + 56 * H + 300
        rows = today({3: {"free": True},
                        8: {"u7": 0, "r7": NOW + 56 * H + 168 * H},
                        5: {"u7": 95, "u5": 30, "r5": now + 2 * H}})
        d = decide(rows, 5, LONG_AGO, now=now)
        self.assertEqual((d["action"], d["target"]), ("switch", 8))


class Reserved(unittest.TestCase):
    """A reserved account (Team plan for sensitive clients) runs sessions of
    its own through `claude-swap run`: the shared login never goes there."""

    def test_left_out_of_the_order_even_with_the_soonest_expiry(self):
        rows = today({2: {"reserved": True, "r7": NOW + 30 * H}})
        self.assertNotIn(2, [r["n"] for r in E["rank"](rows, NOW)])

    def test_never_the_target_of_a_switch(self):
        # #2 alone has room, and it is reserved: wait rather than go there
        rows = today({3: {"u5": 99}, 5: {"u7": 99}, 2: {"reserved": True}})
        d = decide(rows, 3, LONG_AGO)
        self.assertNotEqual(d["target"], 2)
        self.assertEqual(d["action"], "wall")

    def test_never_the_target_of_a_return(self):
        rows = today({2: {"reserved": True, "plan_end": NOW + 20 * H}})
        d = decide(rows, 5, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_a_shared_login_on_a_reserved_account_is_left(self):
        d = decide(today({3: {"reserved": True}}), 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_a_probe_error_on_it_is_not_waited_for(self):
        rows = today({3: {"reserved": True, "error": "URLError",
                          "u5": None, "u7": None}})
        d = decide(rows, 3, LONG_AGO)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_its_free_reset_is_never_spent_by_the_watch(self):
        rows = today({2: {"reserved": True, "u7": 100, "resets": 1,
                          "resets_ends": NOW + 500 * H}})
        d = decide(rows, 3, LONG_AGO, auto_reset=True)
        self.assertNotEqual((d["action"], d["target"]), ("reset", 2))


class Lane(unittest.TestCase):
    """The reserved sessions (claude-swap run) are moved like the shared login,
    but only among the reserved accounts the watch may put them on."""

    def rows(self, over=None):
        rows = today({5: {"u7": 10}})
        for n, kw in {11: {"u5": 0, "u7": 30, "r7": NOW + 100 * H},
                      12: {"u5": 0, "u7": 0, "r7": NOW + 120 * H},
                      13: {"u5": 0, "u7": 5, "r7": NOW + 140 * H}}.items():
            rows.append(acct(n, reserved=True, **kw))
        for r in rows:
            r.update((over or {}).get(r["n"], {}))
        return rows

    def lane(self, rows, lane, pool=(11, 13), state=None):
        return E["lane_decide"](rows, lane, list(pool), NOW, state or {})

    def test_not_the_watchs_without_a_pool_or_off_it(self):
        self.assertIsNone(self.lane(self.rows(), 11, pool=()))
        self.assertIsNone(self.lane(self.rows(), 11, pool=(11,)))
        # put on #12 by hand, which is not in the pool: left alone
        self.assertIsNone(self.lane(self.rows({12: {"u5": 100}}), 12))

    def test_its_account_at_the_limit_hands_them_to_the_other(self):
        d = self.lane(self.rows({11: {"u5": 100, "rate_limited": True,
                                      "r5": NOW + 4 * H}}), 11)
        self.assertEqual((d["action"], d["target"]), ("switch", 13))

    def test_never_onto_a_reserved_account_outside_it_nor_an_ordinary_one(self):
        # #12 and #5 have all the room; the pool is spent: wait instead
        d = self.lane(self.rows({11: {"u5": 100, "r5": NOW + 4 * H},
                                 13: {"u5": 100, "r5": NOW + 2 * H}}), 11)
        self.assertEqual(d["action"], "wall")
        self.assertIsNone(d["target"])
        self.assertEqual(d["wake"], NOW + 2 * H)

    def test_a_move_by_hand_is_kept_until_its_limit(self):
        # #11's week renews first, so it would go first: not over a pick by hand
        d = self.lane(self.rows(), 13, state={"manual": True})
        self.assertEqual((d["action"], d["target"]), ("stay", 13))
        d = self.lane(self.rows({13: {"u5": 100}}), 13, state={"manual": True})
        self.assertEqual((d["action"], d["target"]), ("switch", 11))

    def test_back_to_the_quota_lost_first_once_it_has_room(self):
        d = self.lane(self.rows(), 13, state={"last_switch": NOW - 3600})
        self.assertEqual((d["action"], d["target"]), ("switch", 11))

    def test_the_shared_logins_decision_still_ignores_them(self):
        d = decide(self.rows({3: {"u5": 100}}), 3, LONG_AGO)
        self.assertNotIn(d["target"], (11, 12, 13))


def fab(pct, at=None):
    """A row's Fable limit."""
    return {"Fable": {"pct": pct, "resets_at": at}}


def mgrant(model="Fable", left=1, ends=NOW + 500 * H, gid="m1"):
    return {"id": gid, "left": left, "ends": ends,
            "clears": ["seven_day_overage_included"], "kind": "model",
            "model": model, "five_hour": False, "usable_now": True}


def fgrant(left=1, ends=NOW + 500 * H, gid="f1", five_hour=False):
    clears = ["seven_day", "seven_day_overage_included"] + (["five_hour"] if five_hour else [])
    return {"id": gid, "left": left, "ends": ends, "clears": clears, "kind": "full",
            "model": None, "five_hour": five_hour, "usable_now": True}


class Models(unittest.TestCase):
    """The preferred model's own weekly limit counts like the 5h and the week."""

    def test_a_spent_model_blocks_only_when_it_is_the_preferred_one(self):
        r = acct(2, u7=60, models=fab(100))
        self.assertTrue(E["blocked"](r, "fable"))
        self.assertFalse(E["blocked"](r, "opus"))
        self.assertFalse(E["blocked"](r))

    def test_leaves_an_account_whose_model_is_spent(self):
        d = decide(today({3: {"models": fab(100, NOW + 50 * H)}}), 3, LONG_AGO, model="Fable")
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_with_opus_preferred_a_spent_fable_does_not_move_it(self):
        d = decide(today({3: {"models": fab(100)}}), 3, LONG_AGO, model="opus")
        self.assertEqual(d["action"], "stay")

    def test_the_target_needs_room_on_the_model(self):
        rows = today({3: {"u5": 99}, 5: {"models": fab(97)}})
        d = decide(rows, 3, LONG_AGO, model="Fable")
        self.assertEqual((d["action"], d["target"]), ("switch", 2))

    def test_a_model_reset_with_a_quarter_of_the_week_free_counts_as_room(self):
        r = acct(5, u7=60, models=fab(97), grants=[mgrant()])
        self.assertTrue(E["roomy"](r, NOW, "Fable"))
        r["u7"] = 80
        self.assertFalse(E["roomy"](r, NOW, "Fable"))

    def test_an_account_without_model_figures_is_not_held_back_by_it(self):
        self.assertFalse(E["blocked"](acct(2, u7=60), "Fable"))
        self.assertTrue(E["roomy"](acct(2, u7=60), NOW, "Fable"))

    def test_unblocks_when_the_model_renews(self):
        r = acct(2, u7=60, models=fab(100, NOW + 30 * H))
        self.assertEqual(E["unblock_at"](r, "Fable"), NOW + 30 * H)

    def test_the_lane_leaves_a_seat_whose_model_is_spent(self):
        rows = today({5: {"u7": 10}}) + [
            acct(11, reserved=True, u7=30, r7=NOW + 100 * H, models=fab(100, NOW + 9 * H)),
            acct(13, reserved=True, u7=5, r7=NOW + 140 * H)]
        d = E["lane_decide"](rows, 11, [11, 13], NOW, {}, False, "Fable")
        self.assertEqual((d["action"], d["target"]), ("switch", 13))

    def test_only_a_full_reset_is_held_for_the_order(self):
        self.assertTrue(E["holds_reset"](acct(2, grants=[fgrant()]), NOW))
        self.assertFalse(E["holds_reset"](acct(2, grants=[mgrant()]), NOW))
        self.assertTrue(E["holds_reset"](acct(2, resets=1), NOW))  # rows without grants


class ResetKinds(unittest.TestCase):
    """Each reset is spent on what it empties: a full one on a spent week, a
    model one on the preferred model, or on a week that model filled."""

    def rows(self, **kw):
        fields = {"u7": 60, "r7": NOW + 100 * H, "grants": [],
                  "models": fab(10), "shares": {"Fable": 5}}
        fields.update(kw)
        return today({2: fields})

    def due(self, rows, state=None, model="Fable"):
        return decide(rows, 2, {**LONG_AGO, **(state or {})}, auto_reset=True, model=model)

    def test_a_spent_week_takes_the_full_reset_over_a_model_one(self):
        d = self.due(self.rows(u7=98, grants=[mgrant(), fgrant()], shares={"Fable": 40}))
        self.assertEqual((d["action"], d["target"], d["grant"]["kind"]), ("reset", 2, "full"))

    def test_without_a_full_one_a_model_reset_only_if_it_gives_back_a_quarter(self):
        d = self.due(self.rows(u7=98, grants=[mgrant()], shares={"Fable": 30}))
        self.assertEqual((d["action"], d["grant"]["kind"]), ("reset", "model"))
        d = self.due(self.rows(u7=98, grants=[mgrant()], shares={"Fable": 20}))
        self.assertNotEqual(d["action"], "reset")

    def test_a_week_filled_by_fable_takes_its_reset_with_opus_preferred_too(self):
        d = self.due(self.rows(u7=98, grants=[mgrant()], shares={"Fable": 40}), model="opus")
        self.assertEqual((d["action"], d["grant"]["model"]), ("reset", "Fable"))

    def test_a_spent_model_takes_its_reset_and_stays(self):
        d = self.due(self.rows(models=fab(100), grants=[mgrant()]))
        self.assertEqual((d["action"], d["target"], d["grant"]["kind"]), ("reset", 2, "model"))

    def test_not_with_less_than_a_quarter_of_the_week_left(self):
        d = self.due(self.rows(u7=80, models=fab(100), grants=[mgrant()]))
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_with_opus_preferred_a_spent_fable_is_no_reason_to_spend(self):
        d = self.due(self.rows(models=fab(100), grants=[mgrant()]), model="opus")
        self.assertNotEqual(d["action"], "reset")

    def test_a_kind_tried_lately_or_failed_is_left_alone_but_not_the_other(self):
        rows = self.rows(models=fab(100), grants=[mgrant()])
        self.assertNotEqual(self.due(rows, {"reset_tried": {"2:model:Fable": NOW - H}})["action"], "reset")
        self.assertNotEqual(self.due(rows, {"reset_failed": ["2:model:Fable"]})["action"], "reset")
        self.assertEqual(self.due(rows, {"reset_failed": ["2:full"]})["action"], "reset")
        self.assertEqual(self.due(rows, {"reset_failed": [2]})["action"], "reset")  # older states

    def test_a_full_reset_tried_lately_does_not_fall_back_to_a_model_one(self):
        rows = self.rows(u7=98, grants=[fgrant(), mgrant()], shares={"Fable": 40})
        self.assertNotEqual(self.due(rows, {"reset_tried": {"2:full": NOW - H}})["action"], "reset")

    def test_the_5h_reset_is_for_seats_only(self):
        rows = today({2: dict(u5=100, u7=30, grants=[fgrant(five_hour=True)])})
        self.assertNotEqual(decide(rows, 2, LONG_AGO, auto_reset=True)["action"], "reset")

    def test_the_model_fallback_waits_for_a_renewing_week(self):
        rows = self.rows(u7=98, r7=NOW + 2 * H, grants=[mgrant()], shares={"Fable": 40})
        self.assertNotEqual(self.due(rows)["action"], "reset")

    def test_a_failed_full_reset_does_not_block_the_model_fallback(self):
        rows = self.rows(u7=98, grants=[fgrant(), mgrant()], shares={"Fable": 40})
        d = self.due(rows, {"reset_failed": ["2:full"]})
        self.assertEqual((d["action"], d["grant"]["kind"]), ("reset", "model"))

    def test_spends_the_one_that_lapses_first(self):
        rows = self.rows(models=fab(100), grants=[mgrant(gid="late", ends=NOW + 900 * H),
                                                  mgrant(gid="soon", ends=NOW + 200 * H)])
        self.assertEqual(self.due(rows)["grant"]["id"], "soon")

    def test_a_spent_model_on_a_week_past_three_quarters_takes_the_full_reset(self):
        # no room for a model reset (a quarter of the week is not left): the
        # full one empties the model and the week alike
        d = self.due(self.rows(u7=90, models=fab(100), grants=[mgrant(), fgrant()]))
        self.assertEqual((d["action"], d["target"], d["grant"]["kind"]), ("reset", 2, "full"))

    def test_a_spent_model_with_most_of_the_week_left_keeps_the_full_reset(self):
        rows = self.rows(models=fab(100), grants=[fgrant()])
        self.assertIsNone(E["reset_due"](rows[1], NOW, {}, "Fable"))
        self.assertEqual((self.due(rows)["action"], self.due(rows)["target"]), ("switch", 3))

    def test_a_spent_model_does_not_take_the_full_reset_of_a_week_about_to_renew(self):
        rows = self.rows(u7=90, r7=NOW + 2 * H, models=fab(100), grants=[fgrant()])
        self.assertIsNone(E["reset_due"](rows[1], NOW, {}, "Fable"))
        self.assertNotEqual(self.due(rows)["action"], "reset")

    def test_a_reset_claude_ai_says_cannot_be_spent_now_is_passed_over(self):
        held = dict(mgrant(gid="held", ends=NOW + 200 * H), usable_now=False)
        rows = self.rows(models=fab(100), grants=[held, mgrant(gid="ok", ends=NOW + 900 * H)])
        self.assertEqual(self.due(rows)["grant"]["id"], "ok")
        self.assertNotEqual(self.due(self.rows(models=fab(100), grants=[held]))["action"], "reset")

    def test_an_unusable_full_reset_still_counts_but_lets_the_model_one_go(self):
        full = dict(fgrant(), usable_now=False)
        rows = self.rows(u7=98, grants=[full, mgrant()], shares={"Fable": 40})
        self.assertTrue(E["holds_reset"](rows[1], NOW))
        d = self.due(rows)
        self.assertEqual((d["action"], d["grant"]["kind"]), ("reset", "model"))


class LaneResets(unittest.TestCase):
    """A seat's reset is spent only once every seat in the pool is spent."""

    def rows(self, over=None):
        seats = {11: dict(u5=100, u7=40, r5=NOW + 3 * H, r7=NOW + 100 * H,
                          grants=[fgrant(five_hour=True)]),
                 13: dict(u5=0, u7=10, r7=NOW + 140 * H)}
        for n, kw in (over or {}).items():
            seats[n].update(kw)
        return today({5: {"u7": 10}}) + [acct(n, reserved=True, **kw) for n, kw in seats.items()]

    def lane(self, rows, auto_reset=True):
        return E["lane_decide"](rows, 11, [11, 13], NOW, {}, auto_reset, "Fable")

    def test_no_reset_while_another_seat_has_room(self):
        self.assertEqual(self.lane(self.rows())["action"], "switch")

    def test_every_seat_spent_spends_the_first_ones_reset(self):
        d = self.lane(self.rows({13: dict(u5=100, r5=NOW + 2 * H)}))
        self.assertEqual((d["action"], d["target"], d["grant"]["kind"]), ("reset", 11, "full"))

    def test_without_the_flag_it_waits_at_the_wall(self):
        d = self.lane(self.rows({13: dict(u5=100, r5=NOW + 2 * H)}), auto_reset=False)
        self.assertEqual(d["action"], "wall")

    def test_a_5h_wall_that_lifts_within_half_an_hour_is_waited_out(self):
        d = self.lane(self.rows({13: dict(u5=100, r5=NOW + 5 * 60)}))
        self.assertEqual((d["action"], d["wake"]), ("wall", NOW + 5 * 60))
        d = self.lane(self.rows({13: dict(u5=100, r5=NOW + 3 * H)}))
        self.assertEqual((d["action"], d["target"], d["grant"]["kind"]), ("reset", 11, "full"))

    def test_a_spent_week_is_no_5h_wall(self):
        # what the seat's reset frees is the week: worth it however soon the 5h lifts
        d = self.lane(self.rows({11: dict(u7=100), 13: dict(u5=100, r5=NOW + 5 * 60)}))
        self.assertEqual((d["action"], d["target"], d["grant"]["kind"]), ("reset", 11, "full"))

    def test_a_reset_another_groups_lane_tried_on_a_shared_seat_counts(self):
        # two groups' lanes on one seat spend one quota: a reset the other
        # lane spent (or saw fail) there is not spent again by this one
        rows = self.rows({13: dict(u5=100, r5=NOW + 2 * H)})
        other = {"reset_tried": {"11:full": NOW - 60}, "set_by_watch": 13}
        own = {"set_by_watch": 11, "reset_tried": {"13:full": NOW - 9 * H}}
        view = E["with_resets_of"](own, [other])
        d = E["lane_decide"](rows, 11, [11, 13], NOW, view, True, "Fable")
        self.assertEqual(d["action"], "wall")
        self.assertEqual(view["set_by_watch"], 11)  # the rest is this lane's own
        self.assertEqual(view["reset_tried"], {"11:full": NOW - 60, "13:full": NOW - 9 * H})
        self.assertEqual(own["reset_tried"], {"13:full": NOW - 9 * H})  # left as it was
        failed = E["with_resets_of"](own, [{"reset_failed": ["11:full"]}, {"reset_failed": [11]}])
        self.assertEqual(failed["reset_failed"], ["11:full", 11])
        d = E["lane_decide"](rows, 11, [11, 13], NOW, failed, True, "Fable")
        self.assertEqual(d["action"], "wall")
        # the latest try counts, whichever lane made it
        newer = E["with_resets_of"]({"reset_tried": {"11:full": NOW - 60}},
                                    [{"reset_tried": {"11:full": NOW - 9 * H}}])
        self.assertEqual(newer["reset_tried"]["11:full"], NOW - 60)
        self.assertEqual(E["with_resets_of"](own, [])["reset_tried"], own["reset_tried"])


class LanePass(unittest.TestCase):
    """One look of the watch steps every group's lane on the same rows; a
    reset one lane spends ends that look, since the others would decide on
    figures it has just made stale."""

    def test_the_lanes_are_stepped_in_order_until_one_spends_a_reset(self):
        stepped = []

        def step(k):
            stepped.append(k)
            return k == "kokoima"
        self.assertEqual(E["step_lanes"]([None, "kokoima", "other"], step), [None, "kokoima"])
        self.assertEqual(stepped, [None, "kokoima"])
        self.assertEqual(E["step_lanes"]([None, "other"], step), [None, "other"])
        self.assertEqual(E["step_lanes"]([], step), [])

    def test_one_reset_per_look_on_seats_two_groups_share(self):
        # clienta moves among #2 #3, kokoima among #3 #4; #3 is in both, every
        # seat is at its limit, #3 and #4 each hold a full reset
        rows = [acct(n, reserved=True, u5=100, u7=40, r5=NOW + 3 * H, r7=NOW + 100 * H,
                     grants=[fgrant(five_hour=True, gid=f"f{n}")] if n in (3, 4) else [])
                for n in (2, 3, 4)]
        lanes = {None: ([2, 3], 3, {}), "kokoima": ([3, 4], 3, {})}
        spent, stepped = [], []

        def step(k):  # as the watch's lane_step, spending what it decides
            stepped.append(k)
            pool, on, mem = lanes[k]
            others = [m for x, (_, _, m) in lanes.items() if x != k]
            d = E["lane_decide"](rows, on, pool, NOW, E["with_resets_of"](mem, others),
                                 True, "Fable")
            if d and d["action"] == "reset":
                mem.setdefault("reset_tried", {})[
                    f"{d['target']}:{E['reset_key'](d['grant'])}"] = NOW
                spent.append(d["target"])
                return True
            return False
        self.assertEqual(E["step_lanes"]([None, "kokoima"], step), [None])
        self.assertEqual((spent, stepped), ([3], [None]))
        # without the stop, kokoima, still reading #3 at its limit, would
        # spend #4's reset in the same look and leave the seat just freed
        step("kokoima")
        self.assertEqual(spent, [3, 4])


class GeneralWatch(unittest.TestCase):
    """The shared login's watch (1.22: general is a group with a watch of its
    own): all of general is decide as up to 1.21; a list of seats keeps it on
    those. The shared login is the one place sessions must always have, so
    an account outside the list is kept only as decide keeps any (a pick by
    hand, until it is blocked), unlike a lane on a seat outside its list."""

    def watch(self, rows, active, seats, state=None, auto_reset=False):
        return E["watch_decide"](rows, active, seats, NOW, state or LONG_AGO, auto_reset)

    def test_all_of_general_is_decide_as_up_to_1_21(self):
        for over, auto in (({3: {"u5": 100}}, False), ({1: {"grants": [fgrant()]}}, True),
                           ({}, False)):
            rows = today(over)
            self.assertEqual(self.watch(rows, 3, None, auto_reset=auto),
                             decide(rows, 3, LONG_AGO, auto_reset=auto))

    def test_a_list_keeps_the_shared_login_on_its_seats(self):
        # #5 would be next; only #2 and #3 are the watch's
        rows = today({3: {"u5": 100}})
        self.assertEqual(decide(rows, 3, LONG_AGO)["target"], 5)
        d = self.watch(rows, 3, [2, 3])
        self.assertEqual((d["action"], d["target"]), ("switch", 2))
        d = self.watch(today({3: {"u5": 100}, 2: {"u5": 100}}), 3, [2, 3])
        self.assertEqual(d["action"], "wall")

    def test_a_pick_by_hand_outside_the_list_stays_until_it_is_blocked(self):
        d = self.watch(today(), 5, [2, 3], {"manual": True})
        self.assertEqual((d["action"], d["target"]), ("stay", 5))
        # at its limit it moves, onto the list (#8, next outside it, is not the watch's)
        d = self.watch(today({5: {"u7": 100}}), 5, [2, 3], {"manual": True})
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_the_watchs_own_placement_outside_the_list_moves_onto_it(self):
        # left there before the list was set: back to the list after the dwell
        d = self.watch(today(), 5, [2, 3])
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_no_active_account_picks_one_of_the_list(self):
        d = self.watch(today(), 0, [2, 3])
        self.assertEqual((d["action"], d["target"]), ("switch", 3))
        d = self.watch(today({1: {"u5": 0}}), 0, [2])
        self.assertEqual((d["action"], d["target"]), ("switch", 2))

    def test_its_resets_are_spent_on_its_seats_only(self):
        rows = today({1: {"grants": [fgrant()]}})
        self.assertEqual(self.watch(rows, 3, [1, 3], auto_reset=True)["target"], 1)
        d = self.watch(rows, 3, [2, 3], auto_reset=True)
        self.assertNotEqual(d["action"], "reset")

    def test_the_active_account_outside_the_list_never_has_its_reset_spent(self):
        # cl on #5, picked by hand outside the list, its week spent, holding a
        # full reset: without a list that reset is spent; with one, cl moves
        rows = today({5: {"u7": 100, "grants": [fgrant()]}})
        d = self.watch(rows, 5, None, {"manual": True}, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("reset", 5))
        d = self.watch(rows, 5, [2, 3], {"manual": True}, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("switch", 3))
        # a row without grants (resets counted only) neither
        rows = today({5: {"u7": 100, "resets": 1, "resets_ends": NOW + 500 * H}})
        self.assertEqual(self.watch(rows, 5, None, auto_reset=True)["action"], "reset")
        d = self.watch(rows, 5, [2, 3], auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("switch", 3))

    def test_check_says_what_generals_watch_would_do(self):
        # check's «Now:» never spends a reset; with all of general it is decide
        rows = today({3: {"u5": 100}, 1: {"grants": [fgrant()]}})
        self.assertEqual(E["general_now"](rows, 3, (True, None, True), NOW),
                         (decide(rows, 3), True))
        d, watched = E["general_now"](rows, 3, (True, [2, 3], True), NOW)
        self.assertEqual((d["action"], d["target"], watched), ("switch", 2, True))
        # its watch off: the best account to put cl on by hand, among all of general
        d, watched = E["general_now"](rows, 3, (False, [2, 3], True), NOW)
        self.assertEqual((d["action"], d["target"], watched), ("switch", 5, False))


class WatchPass(unittest.TestCase):
    """One look of the watch (1.22): the shared login's turn first
    (general_step), then each group's lane (step_lanes), and a seat can be in
    general and in a lane group: at most one reset per look among all of
    them, and a reset either tried on a shared seat counts for the other
    (with_resets_of)."""

    def rows(self):
        # #3 in general and in kokoima, its week spent, with a full reset;
        # #4, kokoima's other seat, at its 5h
        return [acct(3, u7=100, r7=NOW + 100 * H, grants=[fgrant(gid="f3")]),
                acct(4, u5=100, u7=40, r5=NOW + 3 * H, r7=NOW + 100 * H)]

    def look(self, rows, watch, general, lane, spent):
        """A look as the watch takes it: general_step's turn, then the lane's,
        each marking the reset it spends on its own memory."""
        def mark(mem, d):
            mem.setdefault("reset_tried", {})[
                f"{d['target']}:{E['reset_key'](d['grant'])}"] = NOW

        def step(k):
            if k == "general":
                d, _, ends = E["general_step"](rows, 3, watch, NOW, general, [lane])
                if ends:
                    mark(general, d)
                    spent.append((k, d["target"]))
                return ends
            d = E["lane_decide"](rows, 3, [3, 4], NOW, E["with_resets_of"](lane, [general]), True)
            if d and d["action"] == "reset":
                mark(lane, d)
                spent.append((k, d["target"]))
                return True
            return False
        return E["step_lanes"](["general", None], step)

    def test_the_shared_logins_reset_ends_the_look(self):
        rows, general, lane, spent = self.rows(), dict(LONG_AGO), {}, []
        self.assertEqual(self.look(rows, (True, None, True), general, lane, spent), ["general"])
        self.assertEqual(spent, [("general", 3)])
        # the next look, on rows claude.ai has not caught up with yet: the
        # lane does not spend #3's reset again, nor does the shared login
        self.assertEqual(self.look(rows, (True, None, True), general, lane, spent),
                         ["general", None])
        self.assertEqual(spent, [("general", 3)])

    def test_a_lanes_reset_on_a_shared_seat_counts_for_the_shared_login(self):
        rows = self.rows()
        lane = {"reset_tried": {"3:full": NOW - 60}}
        d, why, ends = E["general_step"](rows, 3, (True, None, True), NOW, LONG_AGO, [lane])
        self.assertEqual((d["action"], ends, why), ("wall", False, d["reason"]))
        d, _, ends = E["general_step"](rows, 3, (True, None, True), NOW, LONG_AGO, [])
        self.assertEqual((d["action"], d["target"], ends), ("reset", 3, True))
        self.assertEqual(LONG_AGO, {"last_switch": NOW - 10 * H})  # read, never written

    def test_general_without_resets_or_off_leaves_the_reset_to_the_lane(self):
        rows, general, lane, spent = self.rows(), dict(LONG_AGO), {}, []
        d, _, ends = E["general_step"](rows, 3, (True, None, False), NOW, general, [lane])
        self.assertEqual((d["action"], ends), ("wall", False))
        self.assertEqual(E["general_step"](rows, 3, (False, None, True), NOW, general, [lane]),
                         (None, E["GENERAL_OFF"], False))
        self.assertEqual(self.look(rows, (False, None, True), general, lane, spent),
                         ["general", None])
        self.assertEqual(spent, [(None, 3)])


class ResetOutcome(unittest.TestCase):
    """What a spent reset should leave, by its kind."""

    def test_a_full_reset_empties_the_week(self):
        self.assertTrue(E["reset_worked"](fgrant(), acct(2, u7=100), acct(2, u7=1)))
        self.assertFalse(E["reset_worked"](fgrant(), acct(2, u7=100), acct(2, u7=60)))

    def test_on_a_seat_it_empties_the_5h_too(self):
        g, before = fgrant(five_hour=True), acct(11, u5=100, u7=40)
        self.assertFalse(E["reset_worked"](g, before, acct(11, u5=100, u7=0)))
        self.assertTrue(E["reset_worked"](g, before, acct(11, u5=0, u7=0)))

    def test_a_model_reset_empties_the_model_and_gives_its_share_back(self):
        before = acct(2, u7=100, models=fab(77), shares={"Fable": 39})
        self.assertTrue(E["reset_worked"](mgrant(), before, acct(2, u7=61, models=fab(0))))
        self.assertFalse(E["reset_worked"](mgrant(), before, acct(2, u7=95, models=fab(0))))
        self.assertFalse(E["reset_worked"](mgrant(), before, acct(2, u7=61, models=fab(40))))


def holder2(**kw):
    return acct(2, **{"u7": 60, "grants": [fgrant(), mgrant()], **kw})


class ResetFor(unittest.TestCase):
    """What `claude-swap reset <n> [kind]` spends."""

    def test_by_kind(self):
        self.assertEqual(E["reset_for"](holder2(), NOW, "full")["kind"], "full")
        self.assertEqual(E["reset_for"](holder2(), NOW, "fable")["kind"], "model")
        self.assertIsNone(E["reset_for"](holder2(grants=[fgrant()]), NOW, "fable"))

    def test_by_default_what_helps_now(self):
        self.assertEqual(E["reset_for"](holder2(models=fab(100)), NOW, None, "Fable")["kind"], "model")
        self.assertEqual(E["reset_for"](holder2(u7=100), NOW, None, "Fable")["kind"], "full")
        self.assertEqual(E["reset_for"](holder2(), NOW, None, "Fable")["kind"], "full")

    def test_never_one_claude_ai_says_cannot_be_spent_now(self):
        held = dict(fgrant(gid="held", ends=NOW + 100 * H), usable_now=False)
        r = holder2(grants=[held, fgrant(gid="ok"), mgrant()])
        self.assertEqual(E["reset_for"](r, NOW, "full")["id"], "ok")
        self.assertIsNone(E["reset_for"](holder2(grants=[held]), NOW, "full"))
        self.assertIsNone(E["reset_for"](holder2(grants=[held]), NOW, None, "Fable"))


class Wall(unittest.TestCase):
    def test_all_blocked_waits_for_the_soonest_unblock(self):
        rows = today({3: {"u5": 99}, 5: {"u7": 99}, 2: {"u5": 99}})
        d = decide(rows, 3, LONG_AGO)
        self.assertEqual(d["action"], "wall")
        self.assertEqual(d["wake"], NOW + 1.8 * H)  # #2's 5h window resets first


class Resets(unittest.TestCase):
    def holder(self, **kw):
        fields = {"u7": 98, "resets": 1, "resets_ends": NOW + 500 * H,
                  "r7": NOW + 100 * H}
        fields.update(kw)
        return today({2: fields})

    def test_spends_at_98_with_days_to_go(self):
        d = decide(self.holder(), 2, LONG_AGO, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("reset", 2))

    def test_spends_on_an_inactive_account_too(self):
        d = decide(self.holder(), 3, LONG_AGO, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("reset", 2))

    def test_never_spends_without_the_flag(self):
        self.assertNotEqual(decide(self.holder(), 2, LONG_AGO)["action"], "reset")

    def test_not_below_98(self):
        d = decide(self.holder(u7=97), 2, LONG_AGO, auto_reset=True)
        self.assertNotEqual(d["action"], "reset")

    def test_waits_for_a_renewal_less_than_a_day_away(self):
        d = decide(self.holder(r7=NOW + 10 * H), 2, LONG_AGO, auto_reset=True)
        self.assertNotEqual(d["action"], "reset")

    def test_spends_if_the_reset_lapses_before_the_renewal(self):
        rows = self.holder(r7=NOW + 10 * H, resets_ends=NOW + 5 * H)
        d = decide(rows, 2, LONG_AGO, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("reset", 2))

    def test_not_during_cooldown(self):
        d = decide(self.holder(reset_cooldown=NOW + H), 2, LONG_AGO, auto_reset=True)
        self.assertNotEqual(d["action"], "reset")

    def test_not_twice_within_six_hours(self):
        state = {**LONG_AGO, "reset_tried": {"2": NOW - H}}
        d = decide(self.holder(), 2, state, auto_reset=True)
        self.assertNotEqual(d["action"], "reset")

    def test_holder_close_to_98_still_gets_traffic(self):
        # 96% leaves no room by the 7d rule, but reaching 98% is what
        # unlocks its reset, so the aggressive policy still goes there
        d = decide(self.holder(u7=96), 3, LONG_AGO, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("switch", 2))

    def test_not_again_after_a_failed_spend(self):
        state = {**LONG_AGO, "reset_failed": [2]}
        d = decide(self.holder(), 2, state, auto_reset=True)
        self.assertNotEqual(d["action"], "reset")


class LeaveSetting(unittest.TestCase):
    """LEAVE comes from CLAUDE_SWAP_LEAVE, else ~/.claude/claude-swap-leave."""

    def setting(self, env=None, file=None):
        with tempfile.TemporaryDirectory() as home:
            if file is not None:
                os.mkdir(os.path.join(home, ".claude"))
                with open(os.path.join(home, ".claude", "claude-swap-leave"), "w") as f:
                    f.write(file)
            with mock.patch.dict(os.environ, {"HOME": home}):
                os.environ.pop("CLAUDE_SWAP_LEAVE", None)
                if env is not None:
                    os.environ["CLAUDE_SWAP_LEAVE"] = env
                return E["_leave_setting"]()

    def test_defaults_to_98(self):
        self.assertEqual(self.setting(), 98)

    def test_read_from_the_file(self):
        self.assertEqual(self.setting(file="100\n"), 100)

    def test_the_variable_wins_over_the_file(self):
        self.assertEqual(self.setting(env="99", file="100"), 99)

    def test_an_empty_variable_falls_back_to_the_file(self):
        self.assertEqual(self.setting(env="", file="100"), 100)

    def test_keeps_decimals(self):
        self.assertEqual(self.setting(file="99.5"), 99.5)

    def test_nonsense_falls_back_to_the_default(self):
        for v in ("abc", "0", "-5", "101", "nan", "inf"):
            with self.subTest(v=v):
                self.assertEqual(self.setting(file=v), 98)


class SqueezeAt100(unittest.TestCase):
    """With LEAVE at 100 an account is used until its hard limit."""

    def decide(self, rows, active, auto_reset=False):
        return E100["decide"](rows, active, NOW, dict(LONG_AGO), auto_reset)

    def test_stays_at_99(self):
        self.assertEqual(self.decide(today({3: {"u5": 99}}), 3)["action"], "stay")
        self.assertEqual(self.decide(today({3: {"u7": 99}}), 3)["action"], "stay")

    def test_leaves_at_100(self):
        d = self.decide(today({3: {"u5": 100}}), 3)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_a_rate_limit_still_leaves_below_100(self):
        d = self.decide(today({3: {"u5": 99, "rate_limited": True}}), 3)
        self.assertEqual((d["action"], d["target"]), ("switch", 5))

    def test_a_reset_waits_for_the_week_to_be_spent(self):
        fields = {"resets": 1, "resets_ends": NOW + 500 * H, "r7": NOW + 100 * H}
        d = self.decide(today({2: {**fields, "u7": 99}}), 2, auto_reset=True)
        self.assertNotEqual(d["action"], "reset")
        d = self.decide(today({2: {**fields, "u7": 100}}), 2, auto_reset=True)
        self.assertEqual((d["action"], d["target"]), ("reset", 2))


class LaneSoftLeave(unittest.TestCase):
    """watch <g> leave <pct> (1.26): a lane leaves its seat once the 5h
    reaches pct if another seat of its pool has room, so its sessions rarely
    hit the wall; with no seat with room it stays, up to LEAVE as before."""

    def rows(self, over=None):
        rows = [acct(n, reserved=True, u5=0, u7=u7, r7=NOW + h * H)
                for n, u7, h in ((11, 30, 100), (12, 50, 120), (13, 60, 140))]
        for r in rows:
            r.update((over or {}).get(r["n"], {}))
        return rows

    def lane(self, rows, soft, state=None, lane=11, engine=None):
        return (engine or E100)["lane_decide"](rows, lane, [11, 12, 13], NOW,
                                               dict(state or LONG_AGO), soft=soft)

    def test_below_the_soft_level_it_stays(self):
        d = self.lane(self.rows({11: {"u5": 89}}), 90)
        self.assertEqual((d["action"], d["target"]), ("stay", 11))

    def test_past_it_it_goes_to_a_seat_with_room(self):
        d = self.lane(self.rows({11: {"u5": 91}}), 90)
        self.assertEqual((d["action"], d["target"]), ("switch", 12))
        self.assertIn("90%", d["reason"])

    def test_even_over_a_pick_by_hand_and_the_dwell_time(self):
        state = {"manual": True, "last_switch": NOW - 60}
        d = self.lane(self.rows({11: {"u5": 95}}), 90, state=state)
        self.assertEqual((d["action"], d["target"]), ("switch", 12))

    def test_with_no_seat_with_room_it_stays_up_to_the_hard_limit(self):
        full = {12: {"u5": 85}, 13: {"u7": 99}}
        d = self.lane(self.rows({11: {"u5": 95}, **full}), 90)
        self.assertEqual((d["action"], d["target"]), ("stay", 11))
        d = self.lane(self.rows({11: {"u5": 100}, **full}), 90)
        self.assertEqual((d["action"], d["target"]), ("switch", 12))

    def test_unset_it_changes_nothing(self):
        d = self.lane(self.rows({11: {"u5": 95}}), None)
        self.assertEqual((d["action"], d["target"]), ("stay", 11))

    def test_it_never_goes_back_onto_a_seat_past_it(self):
        # on #12 now; #11 is past the soft level: not a target (no room)
        d = self.lane(self.rows({11: {"u5": 91}}), 90, lane=12)
        self.assertNotEqual(d["target"], 11)


class Unblock(unittest.TestCase):
    def test_lifts_at_the_renewal(self):
        r = acct(1, u7=100, r7=NOW + 30 * H)
        self.assertEqual(E["unblock_at"](r), NOW + 30 * H)

    def test_never_lifts_when_the_plan_ends_first(self):
        # #3 on Thu night: week spent, renewal Tue, plan gone Fri 11:06
        r = acct(3, u5=8, u7=98, r7=NOW + 110 * H,
                 plan_end=NOW + 15 * H, cancel_at=NOW + 15 * H)
        self.assertIsNone(E["unblock_at"](r))

    def test_a_downgrade_does_not_stop_it(self):
        r = acct(3, u7=98, r7=NOW + 110 * H,
                 plan_end=NOW + 15 * H, down_at=NOW + 15 * H)
        self.assertEqual(E["unblock_at"](r), NOW + 110 * H)


class Wake(unittest.TestCase):
    def test_wakes_at_the_next_known_event(self):
        d = decide(today(), 3, LONG_AGO)
        self.assertEqual(d["wake"], NOW + 1.8 * H)  # #2's 5h window resets


# The check calendar: eight days, each one a slot from midnight to midnight.
DAYS = [(NOW + k * 24 * H, NOW + (k + 1) * 24 * H) for k in range(8)]
GONE = ("gone", None)


def marks(**r):
    return E["timeline"](r, DAYS)


class Timeline(unittest.TestCase):
    def test_renewal_on_its_day(self):
        m = marks(r7=NOW + 50 * H)
        self.assertEqual(m[2], ("renew", NOW + 50 * H))
        self.assertEqual(m[:2] + m[3:], [None] * 7)

    def test_plan_end_on_its_day_and_no_plan_after(self):
        m = marks(cancel_at=NOW + 37 * H)
        self.assertEqual(m[0], None)
        self.assertEqual(m[1], ("end", NOW + 37 * H))
        self.assertEqual(m[2:], [GONE] * 6)

    def test_a_renewal_after_the_end_shows_as_one_if_resubscribed(self):
        # #3: the Tue renewal only comes if the plan is renewed
        m = marks(r7=NOW + 139 * H, cancel_at=NOW + 37 * H)
        self.assertEqual(m[5], ("would_renew", NOW + 139 * H))
        self.assertEqual(m[2:5] + m[6:], [GONE] * 5)

    def test_end_wins_over_a_renewal_the_same_day(self):
        # #8 renews Sat 06:00 and its plan ends 07:56
        m = marks(r7=NOW + 54 * H, cancel_at=NOW + 56 * H)
        self.assertEqual(m[2], ("end", NOW + 56 * H))

    def test_plan_already_ended(self):
        self.assertEqual(marks(cancel_at=NOW - 5 * H), [GONE] * 8)

    def test_downgrade_on_its_day_and_the_row_goes_on(self):
        m = marks(r7=NOW + 150 * H, down_at=NOW + 30 * H)
        self.assertEqual(m[1], ("down", NOW + 30 * H))
        self.assertEqual(m[6], ("renew", NOW + 150 * H))
        self.assertNotIn(GONE, m)

    def test_fable_reset_on_another_day(self):
        self.assertEqual(marks(r7=NOW + 50 * H, rf=NOW + 80 * H)[3],
                         ("fable", NOW + 80 * H))

    def test_fable_reset_the_same_day_gives_way_to_the_renewal(self):
        self.assertEqual(marks(r7=NOW + 50 * H, rf=NOW + 51 * H)[2],
                         ("renew", NOW + 50 * H))


class Ending(unittest.TestCase):
    def ending(self, u7, r7, end):
        return E["ending"]({"u7": u7, "r7": r7}, end)

    def test_end_before_the_renewal_cuts_the_unused_week(self):
        # #3: 88% used, plan ends before its Tue renewal
        self.assertEqual(self.ending(88, NOW + 139 * H, NOW + 37 * H),
                         {"left": 12, "renews": None, "tail": None,
                          "projected": False})

    def test_renewal_just_before_the_end_leaves_a_short_stretch(self):
        # #8: renews Sat 06:00, plan ends 07:56
        e = self.ending(100, NOW + 56 * H, NOW + 58 * H)
        self.assertEqual((e["left"], e["renews"], e["tail"], e["projected"]),
                         (None, NOW + 56 * H, 2 * H, False))

    def test_later_renewals_are_projected_a_week_apart(self):
        # #5: renews Sun, plan ends 11 days later: last renewal one week on
        e = self.ending(98, NOW + 62 * H, NOW + 313 * H)
        self.assertEqual((e["renews"], e["tail"], e["projected"]),
                         (NOW + 230 * H, 83 * H, True))

    def test_without_data(self):
        self.assertEqual(self.ending(None, None, NOW + 37 * H),
                         {"left": None, "renews": None, "tail": None,
                          "projected": False})


def sub_acc(**kw):
    acc = {"session_key": "sk", "org_id": "org",
           "plan": "default_claude_max_20x", "sub_checked": NOW - 25 * H}
    acc.update(kw)
    return acc


class Subscription(unittest.TestCase):
    def due(self, accounts, tried=None):
        return E["subs_due"](accounts, NOW, tried or {})

    def test_read_once_a_day(self):
        self.assertEqual(self.due([sub_acc()]), [1])
        self.assertEqual(self.due([sub_acc(sub_checked=NOW - 2 * H)]), [])

    def test_never_read_is_due(self):
        acc = sub_acc()
        del acc["sub_checked"]
        self.assertEqual(self.due([acc]), [1])

    def test_skips_free_disabled_and_cookieless_accounts(self):
        self.assertEqual(self.due([sub_acc(plan="default_claude_ai"),
                                   sub_acc(disabled=True),
                                   sub_acc(session_key=None),
                                   sub_acc(org_id=None),
                                   sub_acc()]), [5])

    def test_an_ended_plan_is_still_read_to_catch_a_resubscription(self):
        acc = sub_acc(plan_ends="2026-09-01T00:00:00Z")
        self.assertEqual(self.due([acc]), [1])

    def test_waits_an_hour_after_a_failed_read(self):
        self.assertEqual(self.due([sub_acc()], {"1": NOW - 0.5 * H}), [])
        self.assertEqual(self.due([sub_acc()], {"1": NOW - 2 * H}), [1])

    def test_parses_a_cancellation(self):
        self.assertEqual(
            E["parse_subscription"]({"plan_ending_at": "2026-10-02T09:05:45Z",
                                     "next_charge_at": "2026-10-02T09:05:45Z",
                                     "scheduled_downgrade": None}),
            # the "next charge" of a cancelled plan is its end, not a renewal
            {"plan_ends": "2026-10-02T09:05:45Z", "plan_next": None, "plan_renews": None})

    def test_parses_a_downgrade(self):
        s = {"plan_ending_at": None,
             "scheduled_downgrade": {"plan_type": "claude_pro",
                                     "date": "2026-10-10T00:00:00Z"}}
        self.assertEqual(E["parse_subscription"](s),
                         {"plan_ends": None,
                          "plan_next": {"plan": "claude_pro",
                                        "date": "2026-10-10T00:00:00Z"},
                          "plan_renews": None})

    def test_a_renewed_subscription_clears_the_end(self):
        self.assertEqual(E["parse_subscription"]({"plan_ending_at": None}),
                         {"plan_ends": None, "plan_next": None, "plan_renews": None})

    def test_parses_the_next_renewal(self):
        self.assertEqual(
            E["parse_subscription"]({"plan_ending_at": None, "status": "active",
                                     "next_charge_at": "2026-11-21T15:31:48Z"}),
            {"plan_ends": None, "plan_next": None, "plan_renews": "2026-11-21T15:31:48Z"})


class Billing(unittest.TestCase):
    """What the plan does next, as check and status show it."""
    T = 1_800_000_000  # 2027-01-15

    def iso(self, ts):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")

    def test_a_running_plan_shows_its_renewal(self):
        acc = {"plan_renews": self.iso(self.T + 6 * 86400)}
        self.assertEqual(E["billing"](acc, self.T), ("renews", self.T + 6 * 86400))

    def test_a_cancelled_plan_shows_its_end(self):
        acc = {"plan_ends": self.iso(self.T + 3 * 86400),
               "plan_renews": self.iso(self.T + 9 * 86400)}
        self.assertEqual(E["billing"](acc, self.T)[0], "ends")

    def test_a_booked_downgrade_comes_before_the_renewal(self):
        acc = {"plan_next": {"plan": "claude_pro", "date": self.iso(self.T + 86400)},
               "plan_renews": self.iso(self.T + 86400)}
        self.assertEqual(E["billing"](acc, self.T)[0], "down")

    def test_unknown_or_gone_by_is_a_question_mark(self):
        self.assertEqual(E["billing"]({}, self.T), ("?", None))
        self.assertEqual(E["billing"]({"plan_renews": self.iso(self.T - 60)}, self.T),
                         ("?", None))
        # an end already past does not hide a renewal read since
        acc = {"plan_ends": self.iso(self.T - 86400), "plan_renews": self.iso(self.T + 86400)}
        self.assertEqual(E["billing"](acc, self.T)[0], "renews")


class BilledProbe(unittest.TestCase):
    """Whether check falls back to the billed ratelimit probe."""

    def needed(self, free, web_ok, has_windows):
        return E["needs_billed_probe"](free, web_ok, has_windows)

    def test_not_when_the_cookie_brought_the_windows(self):
        self.assertFalse(self.needed(False, True, True))

    def test_not_for_a_free_plan_that_answered_without_windows(self):
        # #4/#6: claude.ai says free, and Claude Code refuses free plans
        # (403 permission_error), so the probe would only print that refusal
        self.assertFalse(self.needed(True, True, False))

    def test_paid_plan_without_windows_is_still_probed(self):
        self.assertTrue(self.needed(False, True, False))

    def test_without_a_working_cookie_it_is_the_only_source(self):
        # also how a free account that moved to a paid plan gets noticed
        self.assertTrue(self.needed(True, False, False))
        self.assertTrue(self.needed(False, False, False))


class FiveHour(unittest.TestCase):
    """claude.ai sends no 5h window while none is running (4-nov-2026)."""

    def test_no_window_but_a_week_is_zero(self):
        # idle for five hours: five_hour null, seven_day there
        self.assertEqual(E["five_hour"](None, 3.0), 0.0)
        self.assertEqual(E["five_hour"](None, 100.0), 0.0)

    def test_a_running_window_is_kept(self):
        self.assertEqual(E["five_hour"](42.0, 96.0), 42.0)
        self.assertEqual(E["five_hour"](0.0, 0.0), 0.0)

    def test_no_windows_at_all_stays_unknown(self):
        # a free plan, or a reply that failed
        self.assertIsNone(E["five_hour"](None, None))

    def test_idle_accounts_are_back_in_the_rotation(self):
        # the wall of 4-nov: #7 idle at 96% of its week, #1 idle and fresh,
        # #8 spent; every idle one used to read as "no data"
        rows = [acct(7, u5=E["five_hour"](None, 96.0), u7=96, r7=NOW + 60 * H),
                acct(1, u5=E["five_hour"](None, 1.0), u7=1, r7=NOW + 80 * H),
                acct(8, u7=100, r7=NOW + 90 * H)]
        d = E100["decide"](rows, 7, NOW, {"last_switch": NOW - H})
        self.assertEqual(d["action"], "stay")
        rows[0]["u7"] = 100
        d = E100["decide"](rows, 7, NOW, {"last_switch": NOW - H})
        self.assertEqual((d["action"], d["target"]), ("switch", 1))


class ModelSetting(unittest.TestCase):
    def test_fable_unless_set(self):
        self.assertEqual(E["model_setting"]({}), "fable")
        self.assertEqual(E["model_setting"]({"model": "opus"}), "opus")
        self.assertEqual(E["model_setting"]({"model": "  "}), "fable")


class FreeQuota(unittest.TestCase):
    """What a group of accounts has left, summed (100 = one whole account)."""

    def q(self, rows, model="Fable"):
        return E100["free_quota"](rows, NOW, model)

    def test_the_week_and_the_model_are_summed_over_the_group(self):
        q = self.q([acct(1, u7=40, r7=NOW + 10 * H, models=fab(30)),
                    acct(2, u7=90, r7=NOW + 5 * H, models=fab(100))])
        self.assertEqual((q["d7"], q["d7_n"]), (70, 2))
        self.assertEqual((q["model"], q["model_n"]), (70, 2))
        self.assertEqual(q["accounts"], 2)

    def test_5h_counts_only_where_the_week_and_the_model_still_let_it_work(self):
        q = self.q([acct(1, u5=20, u7=40, models=fab(30)),
                    acct(2, u5=0, u7=100, models=fab(10)),     # week spent
                    acct(3, u5=0, u7=50, models=fab(100))])    # Fable spent
        self.assertEqual((q["h5"], q["h5_n"]), (80, 1))

    def test_without_a_model_limit_only_the_week_stops_the_5h(self):
        q = self.q([acct(1, u5=0, u7=50, models=fab(100))], model=None)
        self.assertEqual((q["h5"], q["h5_n"]), (100, 1))
        self.assertIsNone(q["model"])

    def test_the_model_counts_only_where_it_is_known(self):
        q = self.q([acct(1, u7=0, models=fab(40)), acct(2, u7=0)])
        self.assertEqual((q["model"], q["model_n"]), (60, 1))

    def test_out_of_the_rotation_accounts_do_not_count(self):
        q = self.q([acct(1, u7=0), acct(2, u7=0, free=True), acct(3, u7=0, disabled=True),
                    acct(4, u7=0, error="AUTH ERROR"), acct(5, u5=None, u7=None)])
        self.assertEqual((q["accounts"], q["d7"]), (1, 100))

    def test_reserved_seats_count_in_their_own_group(self):
        q = self.q([acct(11, u7=20, reserved=True)])
        self.assertEqual(q["d7"], 80)

    def test_next_is_the_soonest_weekly_renewal_and_what_it_gives_back(self):
        q = self.q([acct(1, u7=40, r7=NOW + 10 * H), acct(2, u7=90, r7=NOW + 5 * H),
                    acct(3, u7=10, r7=NOW - H)])
        self.assertEqual(q["next"], (NOW + 5 * H, 2, 90))
        # claude.ai can report a week a hair over 100%: it gives back 100
        self.assertEqual(self.q([acct(1, u7=101, r7=NOW + H)])["next"][2], 100)

    def test_a_renewal_after_the_plan_ends_never_comes(self):
        q = self.q([acct(1, u7=90, r7=NOW + 5 * H, cancel_at=NOW + 2 * H),
                    acct(2, u7=30, r7=NOW + 9 * H)])
        self.assertEqual(q["next"], (NOW + 9 * H, 2, 30))

    def test_full_resets_left_are_added_up(self):
        q = self.q([acct(1, resets=2), acct(2, resets=None), acct(3, resets=1)])
        self.assertEqual(q["resets"], 3)

    def test_an_empty_group_is_none(self):
        self.assertIsNone(self.q([acct(1, disabled=True)]))


if __name__ == "__main__":
    unittest.main()
