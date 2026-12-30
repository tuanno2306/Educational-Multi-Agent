BEGIN;

-- Do not delete newly added questions accidentally if the database changed.
LOCK TABLE public.questions IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM public.questions) THEN
    RAISE EXCEPTION 'Bảng questions không rỗng; dừng dọn dẹp để tránh mất dữ liệu.';
  END IF;
END;
$$;

CREATE VIEW public.v_student_assessment_context WITH (security_invoker=true) AS
SELECT sp.id AS student_profile_id, s.id AS student_id, s.student_code, s.full_name,
       s.grade_level, c.id AS classroom_id, c.name AS classroom_name, c.school_level,
       at.tree_code, sp.input_mode, sp.plain_text_profile, sp.current_total_score,
       sp.differentiation_band, sp.last_updated_source, sp.updated_at,
       COALESCE(ab.abilities, '[]'::jsonb) AS abilities
FROM public.student_profiles sp
JOIN public.students s ON s.id = sp.student_id
LEFT JOIN public.classrooms c ON c.id = s.classroom_id
JOIN public.ability_trees at ON at.id = sp.ability_tree_id
LEFT JOIN LATERAL (
  SELECT jsonb_agg(jsonb_build_object(
    'dimension_code', ad.code, 'dimension_name', ad.name_vi, 'score', sas.score,
    'rounded_level', sas.rounded_level, 'tier_code', al.tier_code,
    'level_label', al.label_vi, 'level_description', al.description_vi,
    'typical_errors', al.typical_errors, 'score_source', sas.source
  ) ORDER BY ad.display_order) AS abilities
  FROM public.student_ability_scores sas
  JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
  LEFT JOIN public.ability_levels al ON al.dimension_id = ad.id AND al.score = sas.rounded_level
  WHERE sas.student_profile_id = sp.id
) ab ON true;

GRANT SELECT ON public.v_student_assessment_context TO anon, authenticated, service_role;
DROP VIEW public.v_student_simulator_context;
ALTER TABLE public.ability_levels DROP COLUMN simulator_behavior;
DROP TABLE public.questions;

COMMIT;
