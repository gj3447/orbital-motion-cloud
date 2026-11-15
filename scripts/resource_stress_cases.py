"""Portable bounded property/load cases for the OMC selector; no owner effects."""
import math
import random
import time
try:
    import resource
except ImportError:
    resource = None
from scripts import resource_selection as selection


def fuzz_worker(args):
    seed, count, pressure_mib = args
    rng = random.Random(seed)
    pressure = bytearray(pressure_mib * 1024**2)
    for i in range(0, len(pressure), 4096):
        pressure[i] = 1
    tested = rejected = 0
    started = time.monotonic()
    for iteration in range(count):
        n = rng.choice((2, 8, 32))
        offers = {f"offer-{i:02}": {"host": f"host:{i%4}", "provider": f"provider-{i}", "price": rng.randrange(1, 101)}
                  for i in range(n)}
        p = {"schema": "omc-resource-policy/1", "uid": "stress:policy", "revision": 1,
             "objective": rng.choice(("fastest", "cheapest")), "allow_unknown": True, "min_samples": 1,
             "min_success_lower_bound": 0.1, "history_ttl_seconds": 600, "history_limit": 128,
             "max_total_ms": 86400000, "profiles": []}
        size = rng.choice((0, 1, 4096, 1024**2, 16*1024**2))
        contexts = {name: {"task": "research-corpus-audit/v1", "input_bytes": size,
                          "input_sha256": "a"*64, "data_policy_digest": "b"*64, "execution_binding": "c"*64}
                    for name in offers}
        cap = rng.randrange(1, 101)
        oracle = []
        for name, offer in offers.items():
            local = bool(rng.randrange(2)); rate = rng.choice((1000, 10**6, 10**9))
            costs = dict(zip(("build", "queue", "execute", "verify", "rebind", "recovery"),
                             (rng.randrange(0, 5000) for _ in range(6))))
            output = rng.randrange(0, 4096); setup = rng.randrange(0, 100)
            available = rng.random() > .05
            p["profiles"].append({"offer": name, "host": offer["host"], "task": "research-corpus-audit/v1",
                "observed_at_epoch": 100, "ttl_seconds": 300, "available": available, "costs_ms": costs,
                "transfer": {"input_local": local, "input_bytes_per_second": rate,
                             "output_bytes": output, "output_bytes_per_second": rate, "setup_ms": setup},
                "source": {"authority": "OWNER_DECLARED_ESTIMATE", "uri": "fixture:stress", "revision": str(seed),
                           "basis": "Seeded synthetic cases, not device measurements"}})
            total = sum(costs.values()) + setup + (0 if local else math.ceil(1000*size/rate)) + math.ceil(1000*output/rate)
            if available and offer["price"] <= cap:
                oracle.append((total, offer["price"], name) if p["objective"] == "fastest" else (offer["price"], total, name))
        d = selection.select(p, offers, contexts, [], requester="requester", cap=cap, now=101)
        assert d["selected"] == (min(oracle)[2] if oracle else None)
        selection.verify_decision(d, offers)
        d["candidates"][0]["price"] += 1
        try:
            selection.verify_decision(d, offers)
        except ValueError:
            rejected += 1
        else:
            raise AssertionError("Mutated decision was accepted")
        tested += 1
    assert pressure[0] == 1
    return {"seed": seed, "cases": tested, "mutations_rejected": rejected,
            "pressure_mib": pressure_mib, "seconds": time.monotonic()-started,
            "maxrss_kib": (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if resource else None)}
