#!/usr/bin/env python3
"""Revive window after a kill, for every Sniper and DMR weapon. Writes revive_times.json / .csv.

Where the numbers come from (all from the shipped .uasset files, plus the C++ property tooltips
that the editor module /Script/Squad carries in UnrealEditor-Squad.dll):

  Soldier side (one global source; no soldier blueprint or faction overrides it)
    BP_MutableSoldier CDO
      KillDamageThreshold    "If this much damage was taken in one hit by this soldier then it
                              would kill them instead of going incap."
      BoneDamageModifiers    per-bone multipliers (head 3.0, limbs 0.42-0.625)
      BleedingHealthLossRate health lost per second while bleeding, before going incap
      SoldierStaticInfo   -> /Game/Blueprints/Soldiers/SoldierStaticInfo (SQSoldierStaticInfo)
        MaximumReviveTime         "Maximum possible revive time in seconds"
        DamageRevivePenaltyCurve  "Maps damage to revive time penalty. Higher damage can be
                                   configured to cause a shorter revive window"

  Weapon side
    WeaponConfig.DamageFalloffCurve (distance cm -> damage), Max/MinDamageToApply (time-of-flight
    model), projectile DamageTypeToApply. The damage type (BP_SmallArms_DamageType for all 31)
    has no overrides at all, and SQDamageType carries no revive property.

The window is computed as MaximumReviveTime - penalty(one-hit damage), with the hit damage taken
from the falloff curve's peak times the bone multiplier. That composition is compiled C++: it is
INFERRED from the tooltips, not read. Which damage model wins when a weapon has both a falloff
curve and Max/MinDamageToApply is UNKNOWN; the curve is used here because it is the one the
weapon config sets per weapon (both are kept in the JSON).
"""
import sys, os, json, csv
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import squad
from sdk import check, sdk_version, stamped_version
from curve import read_curve

HERE = os.path.dirname(os.path.abspath(__file__))
SOLDIER = '/Game/Blueprints/Soldiers/BP_MutableSoldier'
SNIPER_CATS = ('sniper', 'dmr')

def nm(p):
    return p.split('/')[-1].split('.')[0] if p else None

def eval_curve(keys, x):
    """UE float curve evaluation for the linear/constant keys used here: clamp at both ends.
    An interp mode belongs to the segment *leaving* a key."""
    if not keys: return None
    if x <= keys[0][0]: return keys[0][1]
    if x >= keys[-1][0]: return keys[-1][1]
    for (t0, v0, m0), (t1, v1, _) in zip(keys, keys[1:]):
        if t0 <= x <= t1:
            if m0 == 'Constant': return v0
            if m0 != 'Linear':
                raise ValueError(f'segment from {t0} uses {m0}; add cubic evaluation')
            return v0 + (v1 - v0) * (x - t0) / (t1 - t0)

def cm_where(keys, dmg):
    """distance at which a falling (linear) falloff curve reaches dmg"""
    if keys[0][1] <= dmg: return keys[0][0]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if v0 > dmg >= v1:
            return t0 + (t1 - t0) * (v0 - dmg) / (v0 - v1)
    return keys[-1][0]

def struct_array(pkg, prop):
    v = prop['value']; o, end = v['raw_range']; out = []
    for _ in range(v['count']):
        sub = pkg.read_props(o, end); o = pkg.last_props_end
        out.append({s['name']: s['value'] for s in sub})
    return out

def soldier_globals():
    pkg = squad.load(SOLDIER)
    cdo = {p['name']: p for p in pkg.export_props(pkg.cdo())}
    bones = struct_array(pkg, cdo['BoneDamageModifiers'])
    si_path = cdo['SoldierStaticInfo']['value']
    sipkg = squad.load(si_path)
    si = {p['name']: p['value'] for e in sipkg.exports for p in sipkg.export_props(e)}
    curve_path = si['DamageRevivePenaltyCurve']
    _, keys = read_curve(squad.asset_path(curve_path))
    return {
        'MaximumReviveTime': si['MaximumReviveTime'],
        'DamageRevivePenaltyCurve': curve_path,
        'penalty_keys': [(k['time'], k['value'], k['interp']) for k in keys],
        'KillDamageThreshold': cdo['KillDamageThreshold']['value'],
        'BleedingHealthLossRate': cdo['BleedingHealthLossRate']['value'],
        'BoneDamageModifiers': {b['BoneName']: round(b['DamageMod'], 4) for b in bones},
        'SoldierStaticInfo': si_path,
    }

def damage_fields(d):
    return {k: (val, nm(p)) for k, (val, p) in d.items()
            if any(t in k.lower() for t in ('damage', 'reviv', 'wound', 'incap', 'kill', 'bleed'))
            and not k.lower().endswith('forcefeedback')}

def main():
    check()
    g = soldier_globals()
    head = g['BoneDamageModifiers'].get('Bip01_Head', 1.0)
    W = json.load(open(os.path.join(HERE, 'all_weapons.json')))['weapons']
    rows = []
    for w in W:
        if w['cat'] not in SNIPER_CATS: continue
        gp = '/Game/Blueprints/Items/' + w['asset']
        res, wc = squad.merged(gp)
        proj = wc.get('ProjectileClass', (None, None))[0]
        pres = squad.merged(proj)[0] if proj else {}
        dt = pres.get('DamageTypeToApply', (None, None))
        dtres = squad.merged(dt[0])[0] if dt[0] else {}
        fc = wc.get('DamageFalloffCurve', (None, None))
        fkeys = [(k['time'], round(k['value'], 3)) for k in read_curve(squad.asset_path(fc[0]))[1]] if fc[0] else []
        mx = wc.get('MaxDamageToApply', (None, None)); mn = wc.get('MinDamageToApply', (None, None))
        peak = max(v for _, v in fkeys) if fkeys else None
        far = fkeys[-1][1] if fkeys else None
        r = {
            'weapon': w['name'], 'kit': w['catLabel'], 'asset': w['asset'],
            'projectile': nm(proj), 'damage_type': nm(dt[0]), 'damage_type_src': nm(dt[1]),
            'damage_type_overrides': sorted(dtres),
            'falloff_curve': nm(fc[0]), 'falloff_curve_src': nm(fc[1]),
            'falloff_keys_cm_dmg': fkeys,
            'MaxDamageToApply': mx[0], 'MaxDamageToApply_src': nm(mx[1]),
            'MinDamageToApply': mn[0], 'MinDamageToApply_src': nm(mn[1]),
            'weapon_damage_fields': {k: v[0] for k, v in damage_fields(wc).items()},
            'peak_body_damage': peak, 'far_body_damage': far,
            'peak_head_damage': round(peak * head, 2) if peak is not None else None,
        }
        for part, dmg in (('body', peak), ('head', r['peak_head_damage']),
                          ('head_far', round(far * head, 2) if far is not None else None)):
            if dmg is None: continue
            pen = eval_curve(g['penalty_keys'], dmg)
            r[f'{part}_penalty_s'] = round(pen, 1)
            r[f'{part}_revive_window_s'] = round(max(g['MaximumReviveTime'] - pen, 0.0), 1)
            r[f'{part}_instant_death'] = dmg >= g['KillDamageThreshold']
        # range (m) out to which a headshot still lands in the penalty curve (damage > its first key)
        need = g['penalty_keys'][0][0] / head
        r['head_penalty_until_m'] = None if not fkeys or peak <= need else round(cm_where(fkeys, need) / 100, 1)
        rows.append(r)
    rows.sort(key=lambda r: (r['kit'] != 'Sniper rifle', r['weapon']))

    labels = {
        'MaximumReviveTime': 'READ',
        'DamageRevivePenaltyCurve': 'READ (keys); meaning READ from C++ tooltip',
        'KillDamageThreshold': 'READ; meaning READ from C++ tooltip',
        'BoneDamageModifiers': 'READ',
        'BleedingHealthLossRate': 'READ',
        'damage_type': 'READ',
        'falloff curve / Max/MinDamageToApply': 'READ',
        'which damage model applies': 'UNKNOWN (curve used here)',
        'penalty / revive window per weapon': 'INFERRED (MaximumReviveTime - penalty(one-hit damage after bone multiplier))',
        'head_penalty_until_m': 'INFERRED (falloff curve read as linear in distance cm)',
        'instant death': 'INFERRED (one-hit damage >= KillDamageThreshold)',
        'ReviveRecoveryPerSecond, WoundedHealthLossRate, HealthUponRevival, minimum time between revives': 'UNKNOWN (C++ defaults, not overridden in any asset)',
        'CumulativeRevivePenalty from earlier incaps': 'UNKNOWN value; tooltip says it accumulates per incap and regenerates 1/s',
    }
    out = {'sdk_version': sdk_version(), 'stamped_version': stamped_version(),
           'global': g, 'labels': labels, 'weapons': rows}
    json.dump(out, open(os.path.join(HERE, 'revive_times.json'), 'w'), indent=1)

    cols = ['weapon', 'kit', 'damage_type', 'falloff_curve', 'peak_body_damage', 'far_body_damage',
            'MaxDamageToApply', 'MinDamageToApply',
            'body_revive_window_s', 'peak_head_damage', 'head_penalty_s', 'head_revive_window_s',
            'head_far_revive_window_s', 'head_penalty_until_m', 'head_instant_death',
            'max_revive_time_s', 'kill_damage_threshold', 'source', 'label']
    src = (f"{nm(g['SoldierStaticInfo'])}.MaximumReviveTime; {nm(g['DamageRevivePenaltyCurve'])}; "
           f"BP_MutableSoldier.KillDamageThreshold/BoneDamageModifiers; weapon WeaponConfig.DamageFalloffCurve; "
           f"projectile DamageTypeToApply")
    with open(os.path.join(HERE, 'revive_times.csv'), 'w', newline='') as f:
        wr = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        wr.writeheader()
        for r in rows:
            wr.writerow({**r, 'max_revive_time_s': g['MaximumReviveTime'],
                         'kill_damage_threshold': g['KillDamageThreshold'], 'source': src,
                         'label': 'READ: damage type, curves, thresholds; INFERRED: penalty, window, instant death'})
    print(f"wrote {len(rows)} weapons -> revive_times.json / revive_times.csv")

if __name__ == '__main__':
    main()
