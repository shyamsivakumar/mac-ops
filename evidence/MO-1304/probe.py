import os, runpy, sys, tempfile
os.environ["COORDQ_DIR"] = tempfile.mkdtemp(); os.environ["COORDQ_RULES"] = os.path.abspath("coordinator/config/AGENT-RULES.md")
os.environ["COORDINATOR_MODELS"] = os.path.abspath("coordinator/models.json"); sys.stderr = open(os.devnull, "w")
C = runpy.run_path("coordinator/bin/coordq")
print("push-early line in build launch message:", "Push early. The turn cap can stop" in C["with_rules"]({"message": "build MO-1"}, C["read_rules"]())["message"])
