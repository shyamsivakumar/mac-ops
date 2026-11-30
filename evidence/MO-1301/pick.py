import collections, os, runpy, sys, tempfile
os.environ["COORDQ_DIR"] = tempfile.mkdtemp(); os.environ["COORDINATOR_MODELS"] = os.path.abspath("coordinator/models.json")
sys.stderr = open(os.devnull, "w")
C = runpy.run_path("coordinator/bin/coordq")
prer = collections.Counter(); gate = collections.Counter()
for i in range(60):
    key = f"prereview:o/r#{i}:{'%040x' % i}"
    s = C["_pick_reviewer"](["morph/morph-dsv41flash"], key=key); prer[f"{s['instanceId']}/{s['model']}"] += 1
    g = C["gate_model"](["morph/morph-dsv41flash"], key=f"gate:o/r#{i}:{'%040x' % i}"); gate[f"{g['instanceId']}/{g['model']}"] += 1
print("review list:", [e["id"] for e in C["model_list"].entries("review")])
print("prereview picks (60 keys, Morph builder):", dict(prer))
print("gate picks (60 keys):", dict(gate))
