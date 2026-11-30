import collections, os, runpy, sys, tempfile
os.environ["COORDQ_DIR"] = tempfile.mkdtemp(); os.environ["COORDINATOR_MODELS"] = os.path.abspath("coordinator/models.json")
sys.stderr = open(os.devnull, "w")
C = runpy.run_path("coordinator/bin/coordq")
print("review list:", [e["id"] for e in C["model_list"].entries("review")])
for builder in ("morph/morph-dsv41flash", "gpt-6.2-sol"):
    prer = collections.Counter(); gate = collections.Counter()
    for i in range(60):
        s = C["_pick_reviewer"]([builder], key=f"prereview:o/r#{i}:{'%040x' % i}"); prer[f"{s['instanceId']}/{s['model']}"] += 1
        g = C["gate_model"]([builder], key=f"gate:o/r#{i}:{'%040x' % i}"); gate[f"{g['instanceId']}/{g['model']}"] += 1
    print(f"{builder} builder, prereview picks (60 keys):", dict(prer))
    print(f"{builder} builder, gate picks (60 keys):", dict(gate))
