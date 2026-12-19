"""Night Watch - real-time rule engine (Byte City AI Hackathon, Mission 01).

Entry point. The code lives in the nightwatch/ package; see docs/architecture.md.
Pure Python 3.10+ standard library, no dependencies. Run:  python app.py   (PORT env, default 8000)
Run ONE process only: all night state lives in memory.
"""
from nightwatch.server import run

if __name__ == "__main__":
    run()
