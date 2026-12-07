"""The smallest possible `python` step: read the step's inputs on stdin, answer on stdout.

A `python` step is a URL the kernel fetches and posts to the script runner. This file exists so the
feature has a working example that is also the live check: the inputs arrive as JSON on stdin, and
whatever is printed is the step's output.
"""
import json
import sys

inputs = json.load(sys.stdin) if not sys.stdin.isatty() else {}
print(json.dumps({"said": "hello", "received": inputs, "python": sys.version.split()[0]}))