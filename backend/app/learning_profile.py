"""Project the student's current ability levels for planning and generation."""

import json
import logging
from functools import lru_cache
from pathlib import Path

from app.config import ROOT_DIR


@lru_cache(maxsize=4)
def _tree(path: str):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))["ability_tree"]
    except (OSError, ValueError, KeyError):
        logging.getLogger("eduagent").warning("Không đọc được cây năng lực; dùng mô tả mức trong hồ sơ học sinh.")
        return {}


def build_learning_profile(profile, settings):
    path = Path(getattr(settings, "ability_tree_path", "ability_tree.json"))
    tree = _tree(str(path if path.is_absolute() else ROOT_DIR / path))
    if profile.get("tree_code") and profile["tree_code"] != tree.get("tree_code"):
        tree = {}
    context = {key: profile.get(key) for key in (
        "grade_level", "plain_text_profile", "current_total_score", "differentiation_band", "tree_code",
    )}
    context["ability_tree_name"] = tree.get("name")
    context["curriculum_standard"] = tree.get("curriculum_standard")
    band = next((band for band in tree.get("differentiation_bands", [])
                 if band["code"] == profile.get("differentiation_band")), {})
    context["teaching_strategy"] = band.get("teaching_strategy")
    context["abilities"] = [{key: ability.get(key) for key in (
        "dimension_code", "dimension_name", "score", "rounded_level", "tier_code",
        "level_label", "level_description", "typical_errors",
    )} for ability in profile.get("abilities") or []]
    return context
