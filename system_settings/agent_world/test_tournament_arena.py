"""Pure unit tests for isolated tournament arena rules (no database required)."""
from __future__ import annotations

import math
import random
import unittest
from copy import deepcopy
from unittest.mock import patch

from system_settings.agent_world import tournament_arena, tournament_art_prompt, tournament_battle
from system_settings.agent_world.combat import attributes, catalog as combat_catalog, effects, engine, equipment


def _build_fighter(catalog, actor_id: str, name: str, job_id: str, level: int, gear: list[dict] | None = None):
    progress = tournament_arena._replay_progress(catalog, job_id, level)
    worn = deepcopy(gear or [])
    stats = attributes.attributes(catalog, progress, worn)
    passives = attributes.passives(catalog, progress['skills'], worn)
    entity = engine.fighter(stats, actor_id, level, skills=progress['skills'], passives=passives)
    evidence = {
        'actor_id': actor_id,
        'name': name,
        'catalog_id': catalog.version,
        'job': job_id,
        'profession': catalog.row('professions', job_id)['name'],
        'level': level,
        'stats': stats,
        'skills': progress['skills'],
        'passives': passives,
        'equipment': worn,
    }
    return entity, catalog, evidence


class TournamentArenaUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _ = combat_catalog.bundled()

    def test_soft_balance_levels_compresses_gap_symmetrically(self):
        self.assertEqual(tournament_arena.soft_balance_levels(40, 40), (40, 40))
        self.assertEqual(tournament_arena.soft_balance_levels(39, 32), (37, 34))
        self.assertEqual(tournament_arena.soft_balance_levels(32, 39), (34, 37))
        self.assertEqual(tournament_arena.soft_balance_levels(44, 40), (43, 41))
        self.assertEqual(tournament_arena.soft_balance_levels(44, 36), (41, 39))
        left_eff, right_eff = tournament_arena.soft_balance_levels(99, 1)
        self.assertTrue(1 <= right_eff < left_eff <= 99)

    def test_arena_role_mapping_covers_all_profession_lines(self):
        cases = {
            'job.musician': ('乐律辅助', 1.65, 1.50),
            'job.cleric': ('圣职治疗', 1.85, 1.50),
            'job.naturalist': ('自然守护', 2.05, 1.50),
            'job.priest': ('圣职续航', 1.85, 1.50),
            'job.swordsman': ('近战重装', 2.15, 2.20),
            'job.guardian': ('近战重装', 2.15, 2.20),
            'job.archer': ('敏捷输出', 2.25, 2.20),
            'job.assassin': ('敏捷输出', 2.25, 2.20),
            'job.elementalist': ('法术爆发', 2.10, 1.40),
            'job.occultist': ('法术爆发', 2.10, 1.40),
            'job.cursesinger': ('法术爆发', 2.10, 1.40),
        }
        for job_id, expected in cases.items():
            self.assertEqual(tournament_arena.arena_role(self.catalog, job_id), expected, job_id)
        self.assertEqual(tournament_arena.arena_role(self.catalog, None), ('擂台竞技', 2.10, 1.50))

    def test_prepare_pair_does_not_mutate_inputs_and_scales_level_gear_and_resources(self):
        bow_tpl = next(
            row for row in self.catalog.tables['equipment_templates']
            if row.get('equipment_type') == 'bow'
        )
        staff_tpl = next(
            row for row in self.catalog.tables['equipment_templates']
            if 'staff' in (row.get('equipment_type') or '') or 'wand' in (row.get('equipment_type') or '')
        )
        archer_gear = [{
            'template_id': bow_tpl['id'],
            'name': bow_tpl['name'],
            'slot': bow_tpl['slot'],
            'equipment_type': bow_tpl['equipment_type'],
            'level': 32,
            'quality': 'blue',
            'stats': equipment.base_stats(bow_tpl, 32, 'blue'),
            'affixes': [{'id': 'dexterity', 'stat': 'dexterity', 'value': 10}],
        }]
        mage_gear = [{
            'template_id': staff_tpl['id'],
            'name': staff_tpl['name'],
            'slot': staff_tpl['slot'],
            'equipment_type': staff_tpl['equipment_type'],
            'level': 39,
            'quality': 'gold',
            'stats': equipment.base_stats(staff_tpl, 39, 'gold'),
            'affixes': [{'id': 'intelligence', 'stat': 'intelligence', 'value': 14}],
        }]
        left = _build_fighter(self.catalog, 'actor-mage', '可莉', 'job.elementalist', 39, mage_gear)
        right = _build_fighter(self.catalog, 'actor-archer', '阿尼亚', 'job.archer', 32, archer_gear)
        left_snapshot = deepcopy((left[0], left[2]))
        right_snapshot = deepcopy((right[0], right[2]))

        entities, evidences, arena_meta = tournament_arena.prepare_pair(left, right, random.Random('seed-prep'))

        self.assertEqual((left[0], left[2]), left_snapshot)
        self.assertEqual((right[0], right[2]), right_snapshot)
        self.assertEqual([e['level'] for e in entities], [37, 34])
        self.assertEqual([ev['raw_level'] for ev in evidences], [39, 32])
        self.assertEqual([ev['level'] for ev in evidences], [37, 34])
        self.assertTrue(all(e.get('ignore_level_hit_penalty') for e in entities))
        self.assertEqual(evidences[0]['arena_role'], '法术爆发')
        self.assertEqual(evidences[1]['arena_role'], '敏捷输出')
        self.assertEqual(evidences[0]['hp_multiplier'], 2.10)
        self.assertEqual(evidences[1]['hp_multiplier'], 2.25)
        self.assertEqual(evidences[0]['equipment'][0]['level'], 37)
        self.assertEqual(evidences[1]['equipment'][0]['level'], 34)
        self.assertEqual(evidences[1]['supplies'][0], tournament_arena.ARENA_POTION_NAME)
        self.assertEqual(len(evidences[1]['supplies']), 2)
        self.assertEqual(arena_meta['soft_level_compress'], tournament_arena.SOFT_LEVEL_COMPRESS)
        self.assertFalse(arena_meta['level_hit_penalty'])

    def test_hit_ignores_cross_level_penalty_only_when_flag_enabled(self):
        class _FixedRoll:
            def __init__(self, roll: float):
                self._roll = roll

            def random(self) -> float:
                return self._roll

        low_attacker = {'level': 30, 'stats': {'accuracy': 0.90}, 'states': []}
        high_target = {'level': 40, 'stats': {'evasion': 0.10}, 'states': []}
        # In PVE, 10-level disadvantage applies -20% hit penalty: 0.90 - 0.10 - 0.20 = 0.60
        self.assertFalse(effects.hit(low_attacker, high_target, _FixedRoll(0.70)))
        self.assertTrue(effects.hit(low_attacker, high_target, _FixedRoll(0.55)))
        # In tournament arena, cross-level hit penalty is removed: 0.90 - 0.10 = 0.80
        arena_attacker = {**low_attacker, 'ignore_level_hit_penalty': True}
        self.assertTrue(effects.hit(arena_attacker, high_target, _FixedRoll(0.70)))
        self.assertFalse(effects.hit(arena_attacker, high_target, _FixedRoll(0.85)))

    def test_trigger_supplies_potion_and_all_elixirs_and_overtime_rules(self):
        # Healing potion triggers once below 40% HP and never in overtime.
        base = {'name': 'a1', 'hp': 500, 'mp': 100, 'stats': {'hp_max': 1000}, 'states': [], 'arena_potion': 1}
        self.assertEqual(tournament_arena.trigger_supplies(base, 2, overtime=False), [])
        base['hp'] = 350
        self.assertEqual(tournament_arena.trigger_supplies(base, 201, overtime=True), [])
        self.assertEqual(base['arena_potion'], 1)

        events = tournament_arena.trigger_supplies(base, 3, overtime=False)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['kind'], 'potion')
        self.assertEqual(events[0]['healing'], math.floor(1000 * tournament_arena.ARENA_POTION_RATIO))
        self.assertEqual(base['hp'], 350 + 220)
        self.assertEqual(base['arena_potion'], 0)
        self.assertEqual(tournament_arena.trigger_supplies(base, 4, overtime=False), [])

        # All 5 elixirs trigger cleanly under their conditions; regen is suppressed in overtime.
        for elixir in tournament_arena.ARENA_ELIXIRS:
            fighter = {
                'name': 'a2',
                'hp': 1000 if elixir['trigger'] == 'opening' else 600,
                'mp': 100,
                'stats': {'hp_max': 1000},
                'states': [],
                'arena_potion': 0,
                'arena_elixir': deepcopy(elixir),
                'arena_elixir_used': False,
            }
            if elixir['id'] == 'regen':
                self.assertEqual(tournament_arena.trigger_supplies(fighter, 201, overtime=True), [])
                self.assertFalse(fighter['arena_elixir_used'])
            ev = tournament_arena.trigger_supplies(fighter, 1 if elixir['trigger'] == 'opening' else 5, overtime=False)
            self.assertEqual(len(ev), 1, elixir['id'])
            self.assertEqual(ev[0]['kind'], 'elixir')
            self.assertEqual(ev[0]['summary'], elixir['summary'])
            self.assertTrue(fighter['arena_elixir_used'])
            self.assertTrue(fighter['states'], elixir['id'])
            self.assertEqual(tournament_arena.trigger_supplies(fighter, 6, overtime=False), [])

    def test_apply_momentum_starts_at_round_12_and_caps(self):
        entities = [{'states': []}, {'states': []}]
        self.assertEqual(tournament_arena.apply_momentum(entities, 11), [])
        self.assertEqual(entities[0]['states'], [])

        ev12 = tournament_arena.apply_momentum(entities, 12)
        self.assertEqual(len(ev12), 1)
        self.assertEqual(ev12[0]['kind'], 'arena_momentum')
        self.assertAlmostEqual(entities[0]['states'][0]['value'], 0.05)

        ev40 = tournament_arena.apply_momentum(entities, 40)
        self.assertEqual(ev40, [])
        self.assertAlmostEqual(entities[0]['states'][0]['value'], 1.0)

    def test_simulate_end_to_end_deterministic_and_art_compatible(self):
        left = _build_fighter(self.catalog, 'actor-1', '可莉', 'job.elementalist', 39)
        right = _build_fighter(self.catalog, 'actor-2', '阿尼亚', 'job.archer', 32)
        left_before, right_before = deepcopy((left[0], left[2])), deepcopy((right[0], right[2]))

        report_a = tournament_battle.simulate(left, right, 'match-seed-42')
        report_b = tournament_battle.simulate(left, right, 'match-seed-42')

        self.assertEqual(report_a, report_b)
        self.assertEqual((left[0], left[2]), left_before)
        self.assertEqual((right[0], right[2]), right_before)
        self.assertIn('arena', report_a)
        self.assertEqual([p['raw_level'] for p in report_a['participants']], [39, 32])
        self.assertEqual([p['level'] for p in report_a['participants']], [37, 34])
        self.assertGreaterEqual(len(report_a['rounds']), 3)
        self.assertTrue(tournament_art_prompt.moments(report_a))

    def test_simulate_overtime_draw_contract_preserved(self):
        left = _build_fighter(self.catalog, 'actor-1', '战士甲', 'job.guardian', 40)
        right = _build_fighter(self.catalog, 'actor-2', '骑士乙', 'job.guardian', 40)
        with patch.object(tournament_battle, 'action', return_value=[]):
            report = tournament_battle.simulate(left, right, 'overtime-seed')
        self.assertEqual(len(report['rounds']), 250)
        self.assertEqual(report['reason'], 'overtime_draw')
        round12_events = report['rounds'][11]['events']
        self.assertTrue(any(ev.get('kind') == 'arena_momentum' for ev in round12_events))


if __name__ == '__main__':
    unittest.main()
