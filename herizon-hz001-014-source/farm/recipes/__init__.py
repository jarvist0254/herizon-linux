"""The 25 tournament arms (SPEC 4) as executable recipes.

`from farm.recipes import RECIPES` is the entry point everything else uses --
the bench runner, the gateway's model list, and the report layer.  Importing
this package must never require a GPU, a running daemon, or `farm.client`:
every model client is constructed lazily inside a run.
"""
from farm.recipes.base import (Agent, Recipe, RecipeError, RecipeResult,
                               ResidencyError, RunContext, SelfCertificationError)
from farm.recipes.registry import (CLASSES, RECIPES, TDR_BASES, dense_arms, get,
                                   manifest, sparse_arms)
from farm.recipes.tdr import TDR, TestFailure, failure_digest, parse_pytest_failures

__all__ = [
    "RECIPES", "CLASSES", "TDR_BASES", "Recipe", "RecipeResult", "RecipeError",
    "ResidencyError", "SelfCertificationError", "RunContext", "Agent", "TDR",
    "TestFailure", "parse_pytest_failures", "failure_digest",
    "dense_arms", "sparse_arms", "get", "manifest",
]
