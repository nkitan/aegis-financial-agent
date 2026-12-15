"""Hermetic (offline) tests for the pure helpers in tool_definitions.py.

The other tests in this directory drive the live agent and need Google API
keys / network. These helpers need neither: they only transform transaction
dicts / item names. tool_definitions imports httpx and google.generativeai at
module load even though the pure helpers never call them, so when those
packages are not installed we stub them (and config) in sys.modules before
importing. No keys, network, or backend are required either way.

Run with either:
    python -m pytest tests/test_pure_logic.py
    python tests/test_pure_logic.py
"""

import os
import sys
import types

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _install_import_stubs():
    httpx = types.ModuleType("httpx")
    sys.modules.setdefault("httpx", httpx)

    google = types.ModuleType("google")
    google.__path__ = []  # mark as a package for `import google.generativeai`
    genai = types.ModuleType("google.generativeai")
    genai.configure = lambda **kwargs: None
    genai.GenerativeModel = object
    google.generativeai = genai
    sys.modules.setdefault("google", google)
    sys.modules.setdefault("google.generativeai", genai)

    config = types.ModuleType("config")
    config.BACKEND_API_BASE_URL = "http://localhost:8000/api/v1"
    config.GEMINI_API_KEY = None
    config.BACKEND_API_TOKEN = None
    config.SPOONACULAR_API_KEY = None
    sys.modules.setdefault("config", config)


try:
    import tool_definitions as td
except ImportError:
    _install_import_stubs()
    import tool_definitions as td


def _tx(amount, store="Store", date="2025-01-15", category="Other"):
    return {
        "total_amount": amount,
        "store_name": store,
        "transaction_date": date,
        "category": category,
        "items": [],
    }


# --- extract_ingredients_from_item_name ------------------------------------


def test_extract_ingredients_basic_and_aliases():
    assert td.extract_ingredients_from_item_name("Fresh Tomatoes 500g") == {"tomato"}
    assert td.extract_ingredients_from_item_name("Basmati Rice 5kg") == {"rice"}
    # Hinglish aliases map onto the canonical ingredient.
    assert td.extract_ingredients_from_item_name("Palak Paneer") == {"spinach", "paneer"}
    assert td.extract_ingredients_from_item_name("Aloo Gajar Mix") == {"potato", "carrot"}
    assert td.extract_ingredients_from_item_name("Chai Tea") == {"tea"}


def test_extract_ingredients_whole_words_only():
    # Substring matches must not fire: "tea" in "steak", "egg" in "eggplant".
    assert td.extract_ingredients_from_item_name("Grilled Steak") == set()
    assert td.extract_ingredients_from_item_name("Eggplant") == set()
    assert td.extract_ingredients_from_item_name("") == set()
    assert td.extract_ingredients_from_item_name("Unknown-Item-42") == set()


# --- _analyze_subscriptions -------------------------------------------------


def test_analyze_subscriptions_price_increase():
    txns = [_tx(10, "Netflix", "2025-01-01"), _tx(10, "Netflix", "2025-02-01"),
            _tx(15, "Netflix", "2025-03-01")]
    insights = td._analyze_subscriptions(txns)
    assert len(insights) == 1
    assert insights[0]["type"] == "subscription_price_increase"
    assert insights[0]["old_amount"] == 10
    assert insights[0]["new_amount"] == 15


def test_analyze_subscriptions_stable_and_insufficient_data():
    stable = [_tx(10, "Netflix", d) for d in ("2025-01-01", "2025-02-01", "2025-03-01")]
    assert td._analyze_subscriptions(stable) == []
    assert td._analyze_subscriptions(stable[:2]) == []
    assert td._analyze_subscriptions([]) == []


def test_analyze_subscriptions_zero_amount_does_not_crash():
    # A 0 charge (free trial / refund) used to divide by zero.
    txns = [_tx(0, "Trial", "2025-01-01"), _tx(0, "Trial", "2025-02-01"),
            _tx(50, "Trial", "2025-03-01")]
    assert td._analyze_subscriptions(txns) == []


# --- _analyze_category_trends -----------------------------------------------


def test_analyze_category_trends_increase():
    txns = [_tx(100, date="2025-01-10", category="Groceries"),
            _tx(200, date="2025-02-10", category="Groceries")]
    insights = td._analyze_category_trends(txns)
    assert len(insights) == 1
    assert insights[0]["type"] == "category_spending_increase"
    assert insights[0]["category"] == "Groceries"


def test_analyze_category_trends_flat_and_zero_older_period():
    flat = [_tx(100, date="2025-01-10", category="Groceries"),
            _tx(100, date="2025-02-10", category="Groceries")]
    assert td._analyze_category_trends(flat) == []
    # Zero-spend older month used to divide by zero.
    zeroed = [_tx(0, date="2025-01-10", category="Groceries"),
              _tx(100, date="2025-02-10", category="Groceries")]
    assert td._analyze_category_trends(zeroed) == []


# --- _analyze_merchant_patterns / _analyze_seasonal_patterns ----------------


def test_analyze_merchant_patterns_threshold():
    big = [_tx(150, "BigMart", "2025-01-01"), _tx(150, "BigMart", "2025-01-02")]
    insights = td._analyze_merchant_patterns(big)
    assert len(insights) == 1
    assert insights[0]["merchant"] == "BigMart"
    assert insights[0]["total_spent"] == 300
    assert td._analyze_merchant_patterns([_tx(5, "CornerShop")]) == []


def test_analyze_seasonal_patterns_high_month():
    txns = [_tx(300, date="2025-01-10"), _tx(100, date="2025-02-10"),
            _tx(100, date="2025-03-10")]
    insights = td._analyze_seasonal_patterns(txns)
    assert [i["month_name"] for i in insights] == ["Jan"]
    # Fewer than three months of data: no seasonal claim.
    assert td._analyze_seasonal_patterns(txns[:2]) == []


# --- _detect_spending_anomalies ---------------------------------------------


def test_detect_spending_anomalies_outlier():
    txns = [_tx(10, f"Shop{i}", f"2025-01-{i + 1:02d}") for i in range(8)]
    txns.append(_tx(1000, "YachtShop", "2025-01-20"))
    insights = td._detect_spending_anomalies(txns)
    assert len(insights) == 1
    assert insights[0]["merchant"] == "YachtShop"
    assert insights[0]["amount"] == 1000


def test_detect_spending_anomalies_uniform_and_empty():
    assert td._detect_spending_anomalies([_tx(10, f"S{i}") for i in range(8)]) == []
    assert td._detect_spending_anomalies([]) == []


# --- _fallback_proactive_analysis -------------------------------------------


def test_fallback_spending_spike():
    result = td._fallback_proactive_analysis([_tx(200)], [_tx(100)])
    assert result["insight_found"] is True
    assert result["insight_type"] == "spending_spike"


def test_fallback_duplicate_charge():
    dup = _tx(42, "Cafe", "2025-01-05")
    result = td._fallback_proactive_analysis([dup, dict(dup)], [])
    assert result["insight_found"] is True
    assert result["insight_type"] == "duplicate_charge"


def test_fallback_large_transaction_and_clean():
    recent = [_tx(10, "A", "2025-01-01"), _tx(10, "B", "2025-01-02"),
              _tx(10, "C", "2025-01-03"), _tx(500, "LaptopStore", "2025-01-04")]
    result = td._fallback_proactive_analysis(recent, [])
    assert result["insight_type"] == "unusual_pattern"

    clean = td._fallback_proactive_analysis([_tx(10), _tx(20)], [_tx(15), _tx(15)])
    assert clean["insight_found"] is False


# --- misc pure helpers --------------------------------------------------------


def test_basic_financial_insight_shape():
    insight = td.get_basic_financial_insight()
    assert insight["insight_found"] is True
    for key in ("insight_message", "insight_type", "details", "action_recommended"):
        assert key in insight


def test_summarize_transactions_without_gemini_key():
    # Force the no-key branch regardless of the developer's environment.
    original = td.GEMINI_API_KEY
    td.GEMINI_API_KEY = None
    try:
        result = td.summarize_transactions([_tx(10)], "What did I spend?")
    finally:
        td.GEMINI_API_KEY = original
    assert result == {"error": "GEMINI_API_KEY is not configured."}


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"PASS {name}")
    print(f"{len(tests)} passed")
