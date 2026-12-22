import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from app.agents.practice import PracticeConfig, generation_plan_schema
from app.learning_profile import build_learning_profile


class PracticeTests(unittest.TestCase):
    def test_profile_projects_only_current_levels_and_matching_tree_strategy(self):
        profile = {"grade_level": 5, "tree_code": "gdpt2018_math_k12_v1", "differentiation_band": "can_ho_tro",
                   "full_name": "Not needed", "student_profile_id": "Not needed",
                   "abilities": [{"dimension_code": "mathematical_thinking_reasoning", "score": 2,
                                  "level_label": "Mức hiện tại", "level_description": "Cần hướng dẫn", "typical_errors": ["Suy luận nhảy cóc"]}]}
        context = build_learning_profile(profile, SimpleNamespace())
        self.assertTrue(context["teaching_strategy"])
        self.assertEqual(context["abilities"][0]["level_description"], "Cần hướng dẫn")
        self.assertNotIn("full_name", context)
        self.assertNotIn("student_profile_id", context)
        self.assertNotIn("levels", context)
        other = build_learning_profile({**profile, "tree_code": "another-tree"}, SimpleNamespace())
        self.assertIsNone(other["teaching_strategy"])
        self.assertEqual(other["abilities"], context["abilities"])

    def test_plan_schema_limits_ids_and_global_quotas(self):
        quota = PracticeConfig(multiple_choice=1, fill_blank=0, short_answer=1, written=0)
        schema = generation_plan_schema(quota, ["q1", "q3"])
        slot = {"target_question_ids": ["q3"], "learning_objective": "Quy đổi", "difficulty": "foundation",
                "difficulty_reason": "Củng cố", "support": ""}
        payload = {kind: [slot] * count for kind, count in quota.model_dump().items()}
        self.assertEqual(len(schema.model_validate(payload).multiple_choice), 1)
        with self.assertRaises(ValidationError):
            schema.model_validate({**payload, "written": [slot]})
        with self.assertRaises(ValidationError):
            schema.model_validate({**payload, "multiple_choice": [{**slot, "target_question_ids": ["q99"]}]})
        with self.assertRaises(ValidationError):
            PracticeConfig(multiple_choice=100, written=1)
