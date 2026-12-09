"""Event-driven replay clock and per-contract market state (Phase 3).

State at decision time t is built only from trades with trade_ts_utc < t (no look-ahead).
"""
