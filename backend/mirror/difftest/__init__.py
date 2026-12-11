"""Differential testing: send the same inputs to target and replica, compare, report.

- ``collect``: HTTP only. Sends each case to both and records what came back.
- ``compare``: pure. Categorizes the differences between two responses.
- ``report``: aggregates results by category, rule family and stratum.
"""
