"""TrialDesignBench: evaluation framework for AI agents in clinical trial design.

Harbor executes agents in Docker; this package defines the task schema, task
materialization, grader, scoring rules, aggregation, and provenance.
"""

from trialdesignbench.provenance import package_version

__version__ = package_version()

__all__ = ["__version__"]
