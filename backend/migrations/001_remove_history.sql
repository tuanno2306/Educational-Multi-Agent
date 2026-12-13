-- Current ability scores and profiles remain in place. History is removed.
DROP TRIGGER IF EXISTS trg_student_exam_records_sync ON public.student_exam_records;
DROP FUNCTION IF EXISTS public.trg_sync_profile_after_exam_change();
DROP FUNCTION IF EXISTS public.recalculate_student_profile_from_last_10_exams(uuid, uuid);

CREATE OR REPLACE FUNCTION public.teacher_update_student_profile(
  p_student_profile_id uuid,
  p_ability_scores jsonb DEFAULT NULL,
  p_plain_text_profile text DEFAULT NULL,
  p_input_mode text DEFAULT NULL,
  p_note text DEFAULT NULL,
  p_updated_by uuid DEFAULT NULL
) RETURNS void
LANGUAGE plpgsql
SET search_path TO ''
AS $function$
DECLARE
  v_profile public.student_profiles%rowtype;
  v_score record;
  v_dimension_id uuid;
  v_total numeric(5,2);
BEGIN
  SELECT * INTO v_profile FROM public.student_profiles
  WHERE id = p_student_profile_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Không tìm thấy student_profile: %', p_student_profile_id;
  END IF;

  IF p_ability_scores IS NOT NULL THEN
    FOR v_score IN SELECT key, value::numeric AS score FROM jsonb_each_text(p_ability_scores)
    LOOP
      SELECT id INTO v_dimension_id FROM public.ability_dimensions
      WHERE ability_tree_id = v_profile.ability_tree_id AND code = v_score.key;
      IF v_dimension_id IS NOT NULL THEN
        INSERT INTO public.student_ability_scores (student_profile_id, dimension_id, score, source, updated_at)
        VALUES (p_student_profile_id, v_dimension_id, least(10.00, greatest(1.00, round(v_score.score, 2))), 'teacher_update', now())
        ON CONFLICT (student_profile_id, dimension_id) DO UPDATE
        SET score = EXCLUDED.score, source = EXCLUDED.source, updated_at = now();
      END IF;
    END LOOP;
  END IF;

  SELECT round(sum(score), 2) INTO v_total FROM public.student_ability_scores
  WHERE student_profile_id = p_student_profile_id;
  UPDATE public.student_profiles
  SET plain_text_profile = coalesce(p_plain_text_profile, plain_text_profile),
      input_mode = coalesce(p_input_mode, input_mode),
      current_total_score = coalesce(v_total, current_total_score),
      differentiation_band = public.compute_differentiation_band(coalesce(v_total, current_total_score)),
      last_updated_source = 'teacher_update', updated_at = now()
  WHERE id = p_student_profile_id;
END;
$function$;

DROP VIEW public.v_student_simulator_context;
ALTER TABLE public.student_profiles DROP COLUMN avg_last_10_exam_score, DROP COLUMN exams_counted;

CREATE VIEW public.v_student_simulator_context WITH (security_invoker=true) AS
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
    'simulator_behavior', al.simulator_behavior, 'typical_errors', al.typical_errors,
    'score_source', sas.source
  ) ORDER BY ad.display_order) AS abilities
  FROM public.student_ability_scores sas
  JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
  LEFT JOIN public.ability_levels al ON al.dimension_id = ad.id AND al.score = sas.rounded_level
  WHERE sas.student_profile_id = sp.id
) ab ON true;
GRANT ALL ON public.v_student_simulator_context TO anon, authenticated, service_role;

DROP TABLE public.simulated_answers;
DROP TABLE public.simulation_runs;
DROP TABLE public.student_profile_history;
DROP TABLE public.student_exam_records;
