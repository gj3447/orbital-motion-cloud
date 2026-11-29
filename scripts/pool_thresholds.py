"""Publish and resolve adaptive watermarks for a registered physical thin pool."""
import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import statistics
import subprocess
import sys
import tempfile
import time

GIB = 1024**3
SCHEMA = 'omc-pool-thresholds/v1'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    return type(value) in (float, int) and abs(value) <= sys.float_info.max and math.isfinite(value)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def read(path):
    with Path(path).open() as stream:
        return json.load(stream)


def read_owned(path):
    """Read a bounded regular owner file; reject indirect or shared-writable policy state."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                not info.st_mode & 0o022 and info.st_size <= 2*1024**2, 'Unsafe policy state')
        raw = stream.read(2*1024**2 + 1)
        require(len(raw) <= 2*1024**2, 'Policy state too large')
        return json.loads(raw)


def save(path, value):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def check_policy(p, pool_uuid):
    require(p['schema'] == 'omc-pool-watermark-policy/v1' and p['pool_uuid'] == pool_uuid and pool_uuid, 'Pool policy identity differs')
    keys = ('baseline_stop_percent','baseline_start_percent','min_stop_percent','max_stop_percent',
            'emergency_percent','headroom_floor_bytes','forecast_hours','sample_window_seconds',
            'max_sample_gap_seconds','decision_ttl_seconds','growth_quantile','wait_per_batch_seconds','upward_points_per_hour')
    require(all(number(p[k]) and p[k] > 0 for k in keys), 'Invalid policy number')
    gap = p['baseline_start_percent'] - p['baseline_stop_percent']
    require(type(p['enabled']) is bool and gap > 0 and
            p['min_stop_percent'] <= p['baseline_stop_percent'] <= p['max_stop_percent'] and
            p['max_stop_percent'] + gap < p['emergency_percent'] <= 100, 'Invalid watermark bounds')
    require(type(p['min_rate_samples']) is int and p['min_rate_samples'] >= 2 and
            p['growth_quantile'] <= 1 and p['max_sample_gap_seconds'] <= p['sample_window_seconds'], 'Invalid sampling policy')
    archive_ttl = p.get('archive_state_ttl_seconds',p['sample_window_seconds'])
    require(number(archive_ttl) and archive_ttl>0, 'Invalid archive owner freshness')
    return gap


def result(p, mode, reason, stop, evidence=None):
    start = stop + p['baseline_start_percent'] - p['baseline_stop_percent']
    return dict(schema=SCHEMA, pool_uuid=p['pool_uuid'], mode=mode, reason=reason,
                start_percent=round(start, 6), stop_percent=round(stop, 6),
                policy_sha256=digest(p), decision_id=None, evidence=evidence or {})


def baseline(p, reason):
    return result(p, 'BASELINE', reason, p['baseline_stop_percent'])


def resolve(policy_path, pool_uuid, now=None, *, use_advice=True):
    if policy_path is None:
        default = Path.home()/'.config/omc/pool-thresholds/policy.json'
        if not default.exists():
            # Existing offline planners use the storage owner's configured baseline.
            config_path = Path.home()/'.config/storage-tier/config.json'
            config = read_owned(config_path)
            owner_guard = read(config['guard_config'])
            require(owner_guard['pool_uuid']==pool_uuid,'Owner baseline belongs to another pool')
            owner = config['adaptive']
            start, stop = owner['pool_start_percent'], owner['pool_stop_percent']
            require(number(start) and number(stop) and 0 < stop < start < owner_guard['pool_emergency_percent'], 'Invalid owner baseline')
            return dict(schema=SCHEMA, pool_uuid=pool_uuid, start_percent=start, stop_percent=stop,
                        mode='BASELINE', reason='OWNER_CONFIG', decision_id=None,
                        policy_sha256=digest(dict(pool_uuid=pool_uuid,source=str(config_path),start=start,stop=stop,
                                                  emergency=owner_guard['pool_emergency_percent'])))
        policy_path = default
    path = Path(policy_path)
    p = read_owned(path)
    gap = check_policy(p, pool_uuid)
    if not p['enabled']:
        return baseline(p, 'DISABLED')
    try:
        d = read_owned(path.with_name('decision.json'))
        now = time.time() if now is None else now
        if d['pool_uuid'] != pool_uuid or d['policy_sha256'] != digest(p):
            return baseline(p, 'POLICY_OR_POOL_CHANGED')
        if not number(d['observed_at_epoch']) or not number(d['valid_until_epoch']) or not 0 <= now-d['observed_at_epoch'] <= p['decision_ttl_seconds'] or now>=d['valid_until_epoch']:
            return baseline(p, 'DECISION_EXPIRED')
        body = dict(d)
        fingerprint = body.pop('decision_id')
        require(fingerprint == digest(body) and d['schema']==SCHEMA, 'Invalid decision digest')
        require(isinstance(d['reason'],str) and bool(d['reason']) and isinstance(d['evidence'],dict), 'Invalid published evidence')
        require(d['mode'] in ('BASELINE','ADAPTIVE') and (d['mode']!='BASELINE' or d['stop_percent']==p['baseline_stop_percent']) and number(d['stop_percent']) and number(d['start_percent']) and
                p['min_stop_percent'] <= d['stop_percent'] <= p['max_stop_percent'] and
                math.isclose(d['start_percent']-d['stop_percent'],gap,abs_tol=1e-5) and
                d['stop_percent'] < d['start_percent'] < p['emergency_percent'], 'Invalid published watermarks')
        if use_advice and d['mode']=='ADAPTIVE':
            return apply_advice(path, p, d, now)
        return d
    except FileNotFoundError:
        return baseline(p, 'NO_DECISION')
    except (OSError, ValueError, KeyError, TypeError):
        return baseline(p, 'INVALID_DECISION')


def apply_advice(path, p, decision, now):
    try:
        proposal = read_owned(path.with_name('advice.json'))
        fields = {'base', 'parent', 'actor', 'rationale', 'stop_percent', 'expires_epoch'}
        legacy_fields = fields - {'base'}
        require(set(proposal) in (fields | {'issued_epoch'}, fields, legacy_fields), 'Malformed advice fields')
        if 'issued_epoch' in proposal:
            require(number(proposal['issued_epoch']) and decision['observed_at_epoch'] <= proposal['issued_epoch'] <= now, 'Invalid advice time')
        stop = proposal['stop_percent']
        base = proposal.get('base', proposal['parent'])
        if (base != decision['decision_id'] or
                not number(proposal['expires_epoch']) or not now < proposal['expires_epoch'] <= decision['valid_until_epoch'] or
                not number(stop) or not p['min_stop_percent'] <= stop <= decision['stop_percent']):
            return decision
        require(isinstance(proposal['actor'],str) and 0 < len(proposal['actor']) <= 100 and
                isinstance(proposal['rationale'],str) and 0 < len(proposal['rationale']) <= 500 and
                isinstance(decision.get('evidence'), dict), 'Malformed advice')
    except (OSError, ValueError, KeyError, TypeError):
        return decision
    value = dict(decision)
    value['stop_percent'] = stop
    value['start_percent'] = round(stop + p['baseline_start_percent'] - p['baseline_stop_percent'],6)
    value['reason'] = 'AGENT_PREFERENCE_WITHIN_MEASURED_BOUND'
    value['evidence'] = dict(decision['evidence'], agent_proposal=proposal)
    value.pop('decision_id')
    value['decision_id'] = digest(value)
    return value


def advise(path, pool_uuid, parent, stop, actor, rationale):
    with path.with_name('publisher.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('Pool threshold publisher is busy') from exc
        now = time.time()
        d = resolve(path,pool_uuid,now,use_advice=False)
        p = read_owned(path)
        effective = apply_advice(path, p, d, now) if d['mode']=='ADAPTIVE' else d
        require(d['mode']=='ADAPTIVE' and parent == effective['decision_id'] and
                d['policy_sha256']==digest(p), 'Stale advice input')
        require(number(stop) and p['min_stop_percent'] <= stop <= d['stop_percent'], 'Advice exceeds measured or owner bound')
        prior = (effective['evidence'].get('agent_proposal') or {}).get('issued_epoch',effective['observed_at_epoch'])
        require(stop <= effective['stop_percent'] + p['upward_points_per_hour']*(now-prior)/3600,
                'Advice exceeds the upward rate limit')
        require(isinstance(actor,str) and 0<len(actor)<=100 and isinstance(rationale,str) and 0<len(rationale)<=500, 'Attribution and rationale required')
        save(path.with_name('advice.json'),dict(base=d['decision_id'],parent=effective['decision_id'],actor=actor,rationale=rationale,
            stop_percent=stop,issued_epoch=now,expires_epoch=d['valid_until_epoch']))
        return resolve(path,pool_uuid,now)


def optimize(p, samples, rounds, capacities):
    gap = check_policy(p, p['pool_uuid'])
    if not p['enabled']:
        return baseline(p,'DISABLED')
    size = samples[-1]['size_bytes']
    rates = [];deltas=[];censored_reclaim_intervals=0
    for a,b in zip(samples,samples[1:]):
        elapsed = b['epoch'] - a['epoch']
        if 0 < elapsed <= p['max_sample_gap_seconds'] and a['size_bytes']==b['size_bytes']==size:
            signed_delta=(b['data_percent']-a['data_percent'])*size/100
            if signed_delta < 0:
                censored_reclaim_intervals += 1
                continue
            delta=max(0,signed_delta)
            deltas.append(delta);rates.append(delta/elapsed)
    if not rounds or len(rates)+censored_reclaim_intervals < p['min_rate_samples']:
        return baseline(p,'AWAITING_RATE_SAMPLES')
    if len(rates) < p['min_rate_samples']:
        if censored_reclaim_intervals:
            return result(p, 'ADAPTIVE', 'RECLAIM_CENSORED_RATE_SAMPLES', p['min_stop_percent'], dict(
                rate_samples=len(rates), censored_reclaim_intervals=censored_reclaim_intervals,
                verified_rounds=len(rounds)))
        return baseline(p, 'AWAITING_RATE_SAMPLES')
    require(set(capacities)=={'primary','backup'} and all(number(v) and v>=0 for v in capacities.values()), 'Invalid route headroom')
    require(all(isinstance(r,dict) and isinstance(r.get('id'),str) and r['id'] and
                number(r.get('retired')) and r['retired'] > 0 and
                number(r.get('duration')) and r['duration'] > 0 and
                number(r.get('candidates')) and r['candidates'] >= 0 for r in rounds),
            'Invalid recovery history')
    # Both copies must fit. Conservatively allow one destination byte per source byte.
    horizon = p['forecast_hours'] * 3600
    route_room = min(capacities.values())
    if not route_room:
        return result(p, 'ADAPTIVE', 'ARCHIVE_ROUTE_FULL', p['min_stop_percent'], dict(
            rate_samples=len(rates), verified_rounds=len(rounds), candidate_bytes=rounds[-1]['candidates']))
    historical_growth = sorted(rates)[math.ceil(len(rates)*p['growth_quantile'])-1]
    latest_growth = rates[-1]
    # A reclaim interval can make net pool growth look like zero. Preserve even
    # a one-byte positive latest delta as evidence instead of smoothing it away.
    growth = max(historical_growth, latest_growth)
    batch_rates = [r['retired']/(r['duration']+p['wait_per_batch_seconds']) for r in rounds]
    verified_rate = statistics.median(batch_rates)
    supply = min(verified_rate, route_room/horizon, rounds[-1]['candidates']/horizon)
    if supply <= 0:
        return result(p, 'ADAPTIVE', 'NO_VERIFIED_RECOVERY_CAPACITY', p['min_stop_percent'], dict(
            rate_samples=len(rates), verified_rounds=len(rounds), candidate_bytes=rounds[-1]['candidates'],
            primary_eligible_bytes=capacities['primary'], backup_eligible_bytes=capacities['backup']))
    # Maximize space usable for hot data subject to a reserve covering the forecast
    # and time needed to recover one hysteresis band at the verified net service rate.
    net = supply-growth
    if net <= 0:
        stop = p['min_stop_percent']
        reason = 'RECOVERY_NOT_KEEPING_UP'
        reserve = None
    else:
        band_seconds = (gap/100*size)/net
        reserve = p['headroom_floor_bytes'] + growth*(horizon+band_seconds)
        limit = p['emergency_percent'] - gap - 100*reserve/size
        stop = max(p['min_stop_percent'],min(p['max_stop_percent'],math.floor(limit*100)/100))
        reason = 'FORECAST_EXCEEDS_POLICY_BAND' if limit < stop else 'MEASURED_HEADROOM'
    return result(p,'ADAPTIVE',reason,stop,dict(
        rate_samples=len(rates),sampling_started_epoch=samples[0]['epoch'],pool_sample_epoch=samples[-1]['epoch'],
        verified_rounds=len(rounds),last_round_id=rounds[-1]['id'],net_growth_quantile_Bps=historical_growth,
        latest_growth_Bps=latest_growth,latest_positive_delta_bytes=deltas[-1],
        censored_reclaim_intervals=censored_reclaim_intervals,effective_growth_Bps=growth,
        verified_retirement_Bps=verified_rate,effective_recovery_Bps=supply,
        primary_eligible_bytes=capacities['primary'],backup_eligible_bytes=capacities['backup'],
        candidate_bytes=rounds[-1]['candidates'],required_headroom_bytes=reserve,
        projected_usage_no_new_writes_percent=max(0,samples[-1]['data_percent']-100*supply*horizon/size)))


def add_round(hist, state, now, window):
    last = state.get('last_result') or {}
    end = state.get('finished_at_epoch')
    start = state.get('started_at_epoch')
    if (state.get('status')=='COMPLETE' and last.get('phase')=='COMPLETE' and not last.get('revalidation') and last.get('service_preserved') is True and
            number(start) and number(end) and 0<end-start and 0<=now-end<=window):
        key = last.get('id')
        retired = last.get('source_allocated_bytes_retired')
        candidates = state.get('input_fingerprint',{}).get('candidate_allocated_bytes')
        if isinstance(key,str) and key and number(retired) and retired>0 and number(candidates) and candidates>=retired:
            if not any(r['id']==key for r in hist):
                hist.append(dict(id=key,epoch=end,duration=end-start,retired=retired,candidates=candidates-retired))


def capacity(p):
    if 'archive_watch_policy' in p:
        registration = read_owned(p['archive_watch_policy'])
        require(registration['pool_uuid']==p['pool_uuid'] and registration['owner_config']==p['archive_config'],
                'Archive owner binding changed')
        pins = registration['files']
        release = hashlib.sha256(json.dumps(pins,sort_keys=True).encode()).hexdigest()
        adapter = Path(p['archive_releases'])/release/'archive-hoh-objects.py'
        expected = pins['archive-hoh-objects.py']
    else:
        adapter, expected = Path(p['capacity_cli']), p['capacity_cli_sha256']
    require(adapter.resolve()==adapter and hashlib.sha256(adapter.read_bytes()).hexdigest()==expected,
            'Capacity adapter changed')
    command = [sys.executable,'-B',str(adapter),'capacity','--config',p['archive_config']]
    raw = subprocess.run(command, capture_output=True, check=True, timeout=35, text=True)
    v=json.loads(raw.stdout)
    require(v['schema']=='hoh/archive-capacity@1' and number(v['observed_at_epoch']) and
            0<=time.time()-v['observed_at_epoch']<=p['decision_ttl_seconds'], 'Stale capacity report')
    rows = v['destinations']
    require(isinstance(rows, list) and len(rows)==2 and
            all(isinstance(r, dict) for r in rows) and
            {r['role'] for r in rows} == {'primary','backup'} and
            len({r['volume_uuid'] for r in rows})==2 and
            all(r['volume_uuid']==p['destination_uuids'][r['role']] for r in rows), 'Archive volume identity differs')
    require(all(type(r['eligible_bytes']) is int and type(r['free_bytes']) is int and
                0 <= r['eligible_bytes'] <= r['free_bytes'] for r in rows), 'Impossible archive volume capacity')
    return {r['role']:r['eligible_bytes'] for r in rows}, v['observed_at_epoch']


def history_for(p, path, now):
    # Do not reuse throughput measurements when the selected archive source changes.
    source = {key:p.get(key) for key in ('pool_observation','archive_watch_policy','watch_state',
                                         'archive_config','capacity_cli','destination_uuids')}
    if 'archive_watch_policy' in p:
        source['registration_sha256'] = digest(read_owned(p['archive_config']))
    identity = digest(source)
    fresh = dict(pool_uuid=p['pool_uuid'], route=p['destination_uuids'], source_sha256=identity,
                 samples=[], rounds=[])
    try:
        hist = read_owned(path)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return fresh
    if not isinstance(hist,dict):
        return fresh
    if hist.get('pool_uuid')!=p['pool_uuid'] or hist.get('route')!=p['destination_uuids']:
        fresh['rounds_not_before'] = now
        return fresh
    if hist.get('source_sha256') is None:
        # Pre-lineage records still identify the physical pool. Keep only its measurements;
        # capacity and throughput must be read again from the current archive owner.
        hist = {**fresh, 'samples':hist.get('samples',[])}
    elif hist['source_sha256']!=identity:
        fresh['rounds_not_before'] = now
        return fresh
    try:
        require(number(hist.get('rounds_not_before',0)), 'Invalid history boundary')
        samples = hist['samples']
        rounds = hist['rounds']
        require(isinstance(samples,list) and isinstance(rounds,list),'Invalid history collections')
        for sample in samples:
            require(number(sample['epoch']) and number(sample['size_bytes']) and sample['size_bytes']>0 and
                    number(sample['data_percent']) and 0<=sample['data_percent']<=100,'Invalid historical pool sample')
        require(all(a['epoch']<b['epoch'] for a,b in zip(samples,samples[1:])), 'Unordered samples')
        for r in rounds:
            require(isinstance(r['id'],str) and r['id'] and number(r['epoch']) and
                    number(r['retired']) and r['retired']>0 and number(r['duration']) and r['duration']>0 and
                    number(r['candidates']) and r['candidates']>=0,'Invalid historical round')
        require(len({r['id'] for r in rounds})==len(rounds) and
                all(a['epoch']<=b['epoch'] for a,b in zip(rounds,rounds[1:])), 'Conflicting round history')
    except (ValueError, KeyError, TypeError):
        fresh['reset_reason'] = 'INVALID_MEASUREMENT_HISTORY'
        return fresh
    return hist


def store_decision(path, d, now, ttl):
    d.setdefault('valid_until_epoch',now+ttl)
    d['observed_at_epoch']=now
    d.pop('decision_id')
    d['decision_id']=digest(d)
    save(path.with_name('decision.json'),d)
    return d


def publish(policy_path):
    path=Path(policy_path)
    with path.with_name('publisher.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        p=read_owned(path);check_policy(p,p['pool_uuid'])
        now=time.time()
        if not p['enabled']:
            return store_decision(path,baseline(p,'DISABLED'),now,p['decision_ttl_seconds'])
        try:
            guard = read(p['guard_config'])
            require(guard['pool_uuid']==p['pool_uuid'] and guard['pool_emergency_percent']==p['emergency_percent'],
                    'Storage guard pool or emergency policy changed')
            sample=read(p['pool_observation'])
            require(sample['schema']=='storage-pool-observation/v1','Invalid observation schema')
            require(sample['pool_uuid']==p['pool_uuid'] and number(sample['epoch']) and
                    0<=now-sample['epoch']<=p['max_sample_gap_seconds'] and
                    number(sample['data_percent']) and 0<=sample['data_percent']<=100 and
                    number(sample['size_bytes']) and sample['size_bytes']>0, 'Invalid pool observation')
            history_path=path.with_name('history.json')
            hist = history_for(p, history_path, now)
            for field in ('samples','rounds'):
                hist[field]=[r for r in hist[field] if 0<=now-r['epoch']<=p['sample_window_seconds']]
            samples=hist['samples']
            if samples and sample['epoch']==samples[-1]['epoch']:
                require(all(sample[k]==samples[-1][k] for k in ('data_percent','size_bytes')),
                        'Conflicting observation for the same timestamp')
            if samples and (samples[-1]['size_bytes']!=sample['size_bytes'] or
                            sample['epoch']-samples[-1]['epoch']>p['max_sample_gap_seconds']):
                samples.clear()
            if not samples or sample['epoch']>samples[-1]['epoch']:
                samples.append({k:sample[k] for k in ('epoch','size_bytes','data_percent')})
            elif sample['epoch']<samples[-1]['epoch']:
                raise ValueError('Pool clock regressed')
            watcher = read_owned(p['watch_state'])
            require(isinstance(watcher,dict) and isinstance(watcher.get('last_result') or {},dict) and
                    isinstance(watcher.get('input_fingerprint') or {},dict), 'Malformed archive owner state')
            if number(watcher.get('started_at_epoch')) and watcher['started_at_epoch']>=hist.get('rounds_not_before',0):
                add_round(hist['rounds'],watcher,now,p['sample_window_seconds'])
            save(history_path,hist)
            expires = [now+p['decision_ttl_seconds'], sample['epoch']+p['max_sample_gap_seconds']]
            if watcher.get('status') in ('COMPLETE','RUNNING','IDLE','NO_ELIGIBLE_DATA'):
                state_clock = {'COMPLETE':'finished_at_epoch','RUNNING':'started_at_epoch',
                               'IDLE':'observed_at_epoch','NO_ELIGIBLE_DATA':'observed_at_epoch'}
                owner_epoch = watcher.get(state_clock[watcher['status']])
                owner_ttl = p.get('archive_state_ttl_seconds',p['sample_window_seconds'])
                require(number(owner_epoch) and 0 <= now-owner_epoch < owner_ttl, 'Stale archive owner state')
                expires.append(owner_epoch+owner_ttl)
                room, route_epoch = capacity(p)
                expires.append(route_epoch+p['decision_ttl_seconds'])
                rounds = hist['rounds']
                if rounds:
                    # Throughput and remaining inventory are different measurements. A zero-retirement
                    # or revalidated round can still supply newer evidence about remaining objects.
                    latest = dict(rounds[-1])
                    if watcher['status']=='NO_ELIGIBLE_DATA':
                        latest['candidates']=0
                    elif watcher['status'] in ('RUNNING','COMPLETE'):
                        fingerprint=watcher.get('input_fingerprint') or {}
                        candidates=fingerprint.get('candidate_allocated_bytes')
                        require(number(candidates) and candidates>=0,'Missing archive inventory')
                        retired=(watcher.get('last_result') or {}).get('source_allocated_bytes_retired',0) if watcher['status']=='COMPLETE' else 0
                        require(number(retired) and 0<=retired<=candidates, 'Invalid inventory retirement')
                        latest['candidates']=candidates-retired
                    rounds=[*rounds[:-1],latest]
                    expires.append(latest['epoch']+p['sample_window_seconds'])
                d=optimize(p,samples,rounds,room)
                d['evidence']['capacity_sample_epoch']=route_epoch
            else:
                d=baseline(p,'ARCHIVE_OWNER_NOT_READY')
            previous=resolve(path,p['pool_uuid'],now)
            if d['mode']=='ADAPTIVE':
                prior_time = (previous['evidence'].get('agent_proposal') or {}).get(
                    'issued_epoch',previous.get('observed_at_epoch',now))
                elapsed=max(0,now-prior_time)
                maximum=previous['stop_percent']+p['upward_points_per_hour']*elapsed/3600
                if len(samples)>=2 and samples[-1]['data_percent']<samples[-2]['data_percent']:
                    # A decrease cannot distinguish quiet writes from concurrent reclaim.
                    maximum=previous['stop_percent']
                if d['stop_percent']>maximum:
                    d['evidence']['unlimited_stop_percent']=d['stop_percent']
                    d['stop_percent']=round(maximum,6)
                    d['start_percent']=round(maximum+p['baseline_start_percent']-p['baseline_stop_percent'],6)
            require(time.time()<min(expires),'Observation expired during publication')
            d['valid_until_epoch']=min(expires)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            d=baseline(p,'OBSERVATION_UNAVAILABLE')
            d['evidence']={'failure':type(exc).__name__, 'detail':str(exc)[:250] if isinstance(exc,ValueError) else 'Source unavailable'}
        return store_decision(path,d,now,p['decision_ttl_seconds'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['resolve','publish','advise'])
    parser.add_argument('--policy',type=Path,required=True)
    parser.add_argument('--pool-uuid')
    parser.add_argument('--decision-id')
    parser.add_argument('--stop-percent',type=float)
    parser.add_argument('--actor')
    parser.add_argument('--rationale')
    args=parser.parse_args()
    if args.action=='resolve' and not args.pool_uuid:
        parser.error('resolve requires --pool-uuid')
    if args.action=='advise':
        value=advise(args.policy,args.pool_uuid,args.decision_id,args.stop_percent,args.actor,args.rationale)
    elif args.action=='resolve':
        value=resolve(args.policy,args.pool_uuid)
    else:
        value=publish(args.policy)
    print(json.dumps(value,sort_keys=True))


if __name__=='__main__':
    main()
