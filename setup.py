"""
setup.py — Quick setup verification script.
Run this first to check your environment: python setup.py
"""
import sys
print("=" * 50)
print("  JARVIS — Setup Check")
print("=" * 50)

errors = []

# Check Python version
if sys.version_info < (3, 9):
    errors.append(f"Python 3.9+ required (you have {sys.version})")
else:
    print(f"✅ Python {sys.version_info.major}.{sys.version_info.minor}")

# Check required packages ($0/keyless — no streamlit, no anthropic, no brokerage libs)
packages = [
    ("yfinance", "yfinance"),
    ("pandas", "pandas"),
    ("numpy", "numpy"),
    ("dotenv", "python-dotenv"),
    ("requests", "requests"),
    ("scipy", "scipy"),
    ("sklearn", "scikit-learn"),
    ("yaml", "pyyaml"),
    ("vaderSentiment", "vaderSentiment"),
]

for module, pkg in packages:
    try:
        __import__(module)
        print(f"✅ {pkg}")
    except ImportError:
        errors.append(f"Missing: {pkg} — run: pip install {pkg}")
        print(f"❌ {pkg} — NOT INSTALLED")

# No API keys / no .env secrets needed — Jarvis is $0/keyless (all data free/keyless) and
# manual-only (no brokerage automation; Robinhood positions are pulled read-only via the MCP).

print("\n" + "=" * 50)
if errors:
    print(f"❌ {len(errors)} issues found:")
    for e in errors:
        print(f"   {e}")
    print("\nFix these, then refresh + open the dashboard (below).")
else:
    print("✅ All checks passed!")
print("\nRefresh data:  python run_data.py  &&  python run_scoring.py  &&  python build_dashboard.py")
print("Open terminal: double-click the 'Jarvis Terminal' desktop icon (Jarvis.vbs → output/jarvis_dashboard.html)")
print("=" * 50)
