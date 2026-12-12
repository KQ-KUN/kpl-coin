"""Append the verified 2026 annual finals using the archived Coin Elo model."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
EVENT = 'KPL2026S3'
LEAGUE = '20260004'
SCHEMA = 'coin-official-2.2.0'
MODEL = 'elo-day-official-v2.2.0'
SMOBA = f'https://prod.comp.smoba.qq.com/leaguesite/matches/open?league_id={LEAGUE}'
SCHEDULE = 'https://kplshop-op.timi-esports.qq.com/kplow/getScheduleList'
STAGES = {'lts': 'arena_stage', 'fjs': 'arena_tiebreak', 'tws': 'breakout',
          'tts': 'playoffs', 'zjs': 'grand_final'}


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def annual_series(raw_path, schedule_path, data):
    old_teams = {t['id'] for t in data['teams']}
    official = read(schedule_path)['data']['list']
    cross = {m['scheduleid']: m for m in official}
    raw = read(raw_path)['results']
    if (len(cross) != len(raw) or len(raw) != 54
            or set(cross) != {m['cc_match_id'] for m in raw}):
        raise ValueError('The two official schedules do not cover the same 54 series')
    matches = []
    for m in raw:
        source = cross[m['cc_match_id']]
        a, b = m['camp1'], m['camp2']
        if (m['status'] != 2 or source['schedule_status'] != 4 or source['seasonid'] != EVENT
                or (m['bo'], m['match_stage_name']) != (source['bo_total'], source['stageid'])
                or (a['team_name'], b['team_name'], a['score'], b['score']) != (
                    source['team_a_name'], source['team_b_name'], source['team_a_score'], source['team_b_score'])):
            raise ValueError(f'Official result disagreement: {m["match_id"]}')
        team_a, team_b = (f'smoba:{c["team_id"]}' for c in (a, b))
        if {team_a, team_b} - old_teams or m['win_camp'] not in (1, 2):
            raise ValueError(f'Unverified team or winner: {m["match_id"]}')
        matches.append({
            'id': f'smoba:{LEAGUE}:{m["match_id"]}', 'season_id': EVENT,
            'team_a': {'id': team_a, 'name': a['team_name']},
            'team_b': {'id': team_b, 'name': b['team_name']},
            'start': {'date': m['start_time'][:10]},
            'end': {'provider_end_at': m['end_time'].replace(' ', 'T') + '+08:00'},
            'format': {'best_of': m['bo']}, 'score': {'a': a['score'], 'b': b['score']},
            'winner_id': team_a if m['win_camp'] == 1 else team_b,
            'quality': {'settleable': True},
            'stage': {'category': STAGES[source['stageid']], 'source_name': source['stage_name']},
        })
    matches.sort(key=lambda m: (m['start']['date'], m['id']))
    if len({m['team_' + s]['id'] for m in matches for s in 'ab'}) != 12:
        raise ValueError('Official annual team count mismatch')
    return matches


def generate(raw, schedule, audit_root):
    sys.path.insert(0, str(audit_root / 'scripts'))
    from coin_model import encoded, load_config, replay, validate_matches

    previous_path = ROOT / 'data/coin-official-v2.1.json'
    data = read(previous_path)
    old_rows = data['matches']
    history = audit_root / 'kic2022-audit/snapshot/combined-matches.json'
    existing = read(history)
    new = annual_series(raw, schedule, data)
    all_matches = existing + new
    teams = {t['id']: i for i, t in enumerate(data['teams'])}
    validate_matches(all_matches, set(teams), {s['id'] for s in data['seasons']} | {EVENT})
    model = replay(all_matches, teams, {**load_config(), 'model_version': MODEL})['predictions']
    if [(r['id'], r['available_date'], r['p_a'], r['odds_a'], r['odds_b']) for r in model[:len(old_rows)]] != [
            (r[0], r[2], *r[6:9]) for r in old_rows]:
        raise ValueError('The previous 2,631 match prices must reproduce exactly')
    if len(model) != len(old_rows) + len(new):
        raise ValueError('Replay coverage mismatch')

    final = new[-1]
    if (final['id'], final['score'], final['winner_id'], final['stage']['category']) != (
            f'smoba:{LEAGUE}:2026111401', {'a': 3, 'b': 4}, 'smoba:10003', 'grand_final'):
        raise ValueError('2026 annual final result did not match the independent champion report')
    name = '2026年KPL年度总决赛'
    first, last = new[0]['start']['date'], final['start']['date']
    season_index = len(data['seasons'])
    data['seasons'].append({'id': EVENT, 'name': name, 'first_date': first, 'last_date': last})
    data['honors'].append({'id': EVENT, 'name': name, 'date': last, 'champion_id': final['winner_id'],
                          'final_match_id': final['id'], 'source': SMOBA,
                          'source_class': 'official_schedules_plus_independent_event_report'})

    def index(values, value):
        if value not in values:
            values.append(value)
        return values.index(value)

    qualified = data['quality_statuses'].index('accepted_cross_source')
    played = Counter()
    for m, r in zip(new, model[len(old_rows):], strict=True):
        if m['id'] != r['id']:
            raise ValueError('Replay series order mismatch')
        a, b = (m[f'team_{s}'] for s in 'ab')
        played.update((a['id'], b['id']))
        for team in (a, b):
            data['teams'][teams[team['id']]]['last_date'] = m['start']['date']
        old_rows.append([m['id'], r['date'], r['available_date'], season_index,
                         teams[a['id']], teams[b['id']], r['p_a'], r['odds_a'], r['odds_b'], teams[m['winner_id']],
                         m['score']['a'], m['score']['b'], m['format']['best_of'], index(data['stages'], m['stage']),
                         qualified, index(data['historical_names'], a['name']), index(data['historical_names'], b['name'])])
    for tid, count in played.items():
        data['teams'][teams[tid]]['match_count'] += count
    counts = {key: len(data[key]) for key in ['matches', 'teams', 'seasons', 'honors']}
    data.update(schema_version=SCHEMA, model_version=MODEL, cutoff=last, counts=counts)
    blob = encoded(data, compact=True)
    if len(blob) > 524288:
        raise ValueError('Over runtime budget')
    manifest = {'schema_version': SCHEMA, 'model_version': MODEL, 'counts': counts,
                'budget_bytes': 524288, 'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob),
                'params_basis': 'unchanged_V1_parameters', 'ledger_sha256': digest(ROOT / 'runtime/ledger.mjs'),
                'sources': {'smoba': {'url': SMOBA, 'sha256': digest(raw)},
                            'kpl_schedule': {'url': SCHEDULE, 'seasonid': EVENT, 'sha256': digest(schedule)},
                            'frozen_inputs': {'v2.1': digest(previous_path), 'matches': digest(history),
                                              'elo': digest(audit_root / 'scripts/coin_model.py'),
                                              'parameters': digest(audit_root / 'config/model-v1.json')}}}
    (ROOT / 'data/coin-official-v2.2.json').write_bytes(blob)
    (ROOT / 'data/official-manifest-v2.2.json').write_bytes(encoded(manifest))
    print(counts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ['smoba-matches', 'kpl-schedule', 'coin-audit']:
        parser.add_argument('--' + option, type=Path, required=True)
    args = parser.parse_args()
    generate(args.smoba_matches.resolve(), args.kpl_schedule.resolve(), args.coin_audit.resolve())
