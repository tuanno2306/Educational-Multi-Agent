-- Schema gốc (baseline) của schema public cho hệ thống Educational Multi-Agent (Postgres 17).
-- Baseline này đã bao gồm nội dung của backend/migrations/001_remove_history.sql; khi cài mới chỉ cần chạy tiếp các migration từ 002 trở đi.
-- Thứ tự khởi tạo CSDL mới: chạy baseline.sql trước, sau đó chạy seed_ability_tree.sql.

CREATE TABLE public.ability_dimensions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ability_tree_id uuid NOT NULL,
    code text NOT NULL,
    name_vi text NOT NULL,
    name_en text,
    description_vi text NOT NULL,
    weight numeric(4,2) DEFAULT 1.00 NOT NULL,
    display_order integer NOT NULL,
    CONSTRAINT ability_dimensions_weight_check CHECK ((weight > (0)::numeric))
);

CREATE TABLE public.ability_levels (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    dimension_id uuid NOT NULL,
    score integer NOT NULL,
    tier_code text NOT NULL,
    label_vi text NOT NULL,
    description_vi text NOT NULL,
    typical_errors jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT ability_levels_score_check CHECK (((score >= 1) AND (score <= 10))),
    CONSTRAINT ability_levels_tier_code_check CHECK ((tier_code = ANY (ARRAY['can_ho_tro'::text, 'dat_chuan'::text, 'kha'::text, 'gioi'::text])))
);

CREATE TABLE public.ability_trees (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    tree_code text NOT NULL,
    name_vi text NOT NULL,
    subject text DEFAULT 'Toán học'::text NOT NULL,
    curriculum_standard text DEFAULT 'Chương trình GDPT 2018 (Thông tư 32/2018/TT-BGDĐT)'::text NOT NULL,
    grade_min integer DEFAULT 1 NOT NULL,
    grade_max integer DEFAULT 12 NOT NULL,
    scale_min integer DEFAULT 1 NOT NULL,
    scale_max integer DEFAULT 10 NOT NULL,
    total_score integer DEFAULT 50 NOT NULL,
    differentiation_bands jsonb DEFAULT '[]'::jsonb NOT NULL,
    version text DEFAULT '2.0'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ability_trees_check CHECK ((((grade_max >= 1) AND (grade_max <= 12)) AND (grade_max >= grade_min))),
    CONSTRAINT ability_trees_grade_min_check CHECK (((grade_min >= 1) AND (grade_min <= 12)))
);

CREATE TABLE public.classrooms (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    teacher_id uuid,
    name text NOT NULL,
    grade_level integer NOT NULL,
    school_level text GENERATED ALWAYS AS (
CASE
    WHEN (grade_level <= 5) THEN 'tieu_hoc'::text
    WHEN (grade_level <= 9) THEN 'thcs'::text
    ELSE 'thpt'::text
END) STORED,
    academic_year text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT classrooms_grade_level_check CHECK (((grade_level >= 1) AND (grade_level <= 12)))
);

CREATE TABLE public.document_indexes (
    document_id uuid NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    collection_name text NOT NULL,
    embedding_model text NOT NULL,
    chunk_count integer DEFAULT 0 NOT NULL,
    error_message text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT document_indexes_chunk_count_check CHECK ((chunk_count >= 0)),
    CONSTRAINT document_indexes_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'indexing'::text, 'ready'::text, 'failed'::text])))
);

CREATE TABLE public.documents (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title text NOT NULL,
    doc_type text NOT NULL,
    grade_level integer NOT NULL,
    topic_name text,
    storage_path text,
    extracted_text text,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT documents_doc_type_check CHECK ((doc_type = ANY (ARRAY['syllabus'::text, 'textbook'::text, 'lesson_plan'::text, 'worksheet'::text, 'reference'::text]))),
    CONSTRAINT documents_grade_level_check CHECK (((grade_level >= 1) AND (grade_level <= 12)))
);

CREATE TABLE public.question_dataset_sources (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name text NOT NULL,
    source_uri text,
    storage_path text,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT question_dataset_sources_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'indexing'::text, 'ready'::text, 'failed'::text])))
);

CREATE TABLE public.student_ability_scores (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    student_profile_id uuid NOT NULL,
    dimension_id uuid NOT NULL,
    score numeric(4,2) NOT NULL,
    rounded_level integer GENERATED ALWAYS AS (LEAST(10, GREATEST(1, (round(score))::integer))) STORED,
    source text DEFAULT 'initial'::text NOT NULL,
    teacher_note text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT student_ability_scores_score_check CHECK (((score >= 1.00) AND (score <= 10.00))),
    CONSTRAINT student_ability_scores_source_check CHECK ((source = ANY (ARRAY['initial'::text, 'exam_submission'::text, 'rolling_10_avg'::text, 'teacher_update'::text])))
);

CREATE TABLE public.student_profiles (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    student_id uuid NOT NULL,
    ability_tree_id uuid NOT NULL,
    input_mode text DEFAULT 'structured'::text NOT NULL,
    plain_text_profile text,
    current_total_score numeric(5,2),
    differentiation_band text,
    last_updated_source text DEFAULT 'initial'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT student_profiles_current_total_score_check CHECK (((current_total_score >= 5.00) AND (current_total_score <= 50.00))),
    CONSTRAINT student_profiles_differentiation_band_check CHECK ((differentiation_band = ANY (ARRAY['can_ho_tro'::text, 'dat_chuan'::text, 'kha'::text, 'gioi'::text]))),
    CONSTRAINT student_profiles_input_mode_check CHECK ((input_mode = ANY (ARRAY['plain_text'::text, 'structured'::text, 'hybrid'::text]))),
    CONSTRAINT student_profiles_last_updated_source_check CHECK ((last_updated_source = ANY (ARRAY['initial'::text, 'exam_submission'::text, 'rolling_10_avg'::text, 'teacher_update'::text])))
);

CREATE TABLE public.students (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    classroom_id uuid,
    student_code text,
    full_name text NOT NULL,
    grade_level integer NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT students_grade_level_check CHECK (((grade_level >= 1) AND (grade_level <= 12)))
);

CREATE VIEW public.v_student_assessment_context WITH (security_invoker='true') AS
 SELECT sp.id AS student_profile_id,
    s.id AS student_id,
    s.student_code,
    s.full_name,
    s.grade_level,
    c.id AS classroom_id,
    c.name AS classroom_name,
    c.school_level,
    at.tree_code,
    sp.input_mode,
    sp.plain_text_profile,
    sp.current_total_score,
    sp.differentiation_band,
    sp.last_updated_source,
    sp.updated_at,
    COALESCE(ab.abilities, '[]'::jsonb) AS abilities
   FROM ((((public.student_profiles sp
     JOIN public.students s ON ((s.id = sp.student_id)))
     LEFT JOIN public.classrooms c ON ((c.id = s.classroom_id)))
     JOIN public.ability_trees at ON ((at.id = sp.ability_tree_id)))
     LEFT JOIN LATERAL ( SELECT jsonb_agg(jsonb_build_object('dimension_code', ad.code, 'dimension_name', ad.name_vi, 'score', sas.score, 'rounded_level', sas.rounded_level, 'tier_code', al.tier_code, 'level_label', al.label_vi, 'level_description', al.description_vi, 'typical_errors', al.typical_errors, 'score_source', sas.source) ORDER BY ad.display_order) AS abilities
           FROM ((public.student_ability_scores sas
             JOIN public.ability_dimensions ad ON ((ad.id = sas.dimension_id)))
             LEFT JOIN public.ability_levels al ON (((al.dimension_id = ad.id) AND (al.score = sas.rounded_level))))
          WHERE (sas.student_profile_id = sp.id)) ab ON (true));

CREATE FUNCTION public.compute_differentiation_band(p_total numeric) RETURNS text
    LANGUAGE sql IMMUTABLE
    SET search_path TO ''
    AS $$
  select case
    when p_total is null then null
    when p_total <= 15 then 'can_ho_tro'
    when p_total <= 30 then 'dat_chuan'
    when p_total <= 40 then 'kha'
    else 'gioi'
  end;
$$;

CREATE FUNCTION public.teacher_update_student_profile(p_student_profile_id uuid, p_ability_scores jsonb DEFAULT NULL::jsonb, p_plain_text_profile text DEFAULT NULL::text, p_input_mode text DEFAULT NULL::text, p_note text DEFAULT NULL::text, p_updated_by uuid DEFAULT NULL::uuid) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO ''
    AS $$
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
$$;

ALTER TABLE ONLY public.ability_dimensions
    ADD CONSTRAINT ability_dimensions_ability_tree_id_code_key UNIQUE (ability_tree_id, code);

ALTER TABLE ONLY public.ability_dimensions
    ADD CONSTRAINT ability_dimensions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.ability_levels
    ADD CONSTRAINT ability_levels_dimension_id_score_key UNIQUE (dimension_id, score);

ALTER TABLE ONLY public.ability_levels
    ADD CONSTRAINT ability_levels_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.ability_trees
    ADD CONSTRAINT ability_trees_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.ability_trees
    ADD CONSTRAINT ability_trees_tree_code_key UNIQUE (tree_code);

ALTER TABLE ONLY public.classrooms
    ADD CONSTRAINT classrooms_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.document_indexes
    ADD CONSTRAINT document_indexes_pkey PRIMARY KEY (document_id);

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.question_dataset_sources
    ADD CONSTRAINT question_dataset_sources_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.student_ability_scores
    ADD CONSTRAINT student_ability_scores_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.student_ability_scores
    ADD CONSTRAINT student_ability_scores_student_profile_id_dimension_id_key UNIQUE (student_profile_id, dimension_id);

ALTER TABLE ONLY public.student_profiles
    ADD CONSTRAINT student_profiles_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.student_profiles
    ADD CONSTRAINT student_profiles_student_id_ability_tree_id_key UNIQUE (student_id, ability_tree_id);

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_student_code_key UNIQUE (student_code);

CREATE INDEX idx_ability_dimensions_tree_id ON public.ability_dimensions USING btree (ability_tree_id);

CREATE INDEX idx_ability_levels_dimension_id ON public.ability_levels USING btree (dimension_id);

CREATE INDEX idx_classrooms_teacher_id ON public.classrooms USING btree (teacher_id);

CREATE INDEX idx_documents_grade_topic ON public.documents USING btree (grade_level, topic_name);

CREATE INDEX idx_student_ability_scores_dimension_id ON public.student_ability_scores USING btree (dimension_id);

CREATE INDEX idx_student_ability_scores_profile_id ON public.student_ability_scores USING btree (student_profile_id);

CREATE INDEX idx_student_profiles_student_id ON public.student_profiles USING btree (student_id);

CREATE INDEX idx_student_profiles_tree_id ON public.student_profiles USING btree (ability_tree_id);

CREATE INDEX idx_students_classroom_id ON public.students USING btree (classroom_id);

ALTER TABLE ONLY public.ability_dimensions
    ADD CONSTRAINT ability_dimensions_ability_tree_id_fkey FOREIGN KEY (ability_tree_id) REFERENCES public.ability_trees(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.ability_levels
    ADD CONSTRAINT ability_levels_dimension_id_fkey FOREIGN KEY (dimension_id) REFERENCES public.ability_dimensions(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.document_indexes
    ADD CONSTRAINT document_indexes_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.student_ability_scores
    ADD CONSTRAINT student_ability_scores_dimension_id_fkey FOREIGN KEY (dimension_id) REFERENCES public.ability_dimensions(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.student_ability_scores
    ADD CONSTRAINT student_ability_scores_student_profile_id_fkey FOREIGN KEY (student_profile_id) REFERENCES public.student_profiles(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.student_profiles
    ADD CONSTRAINT student_profiles_ability_tree_id_fkey FOREIGN KEY (ability_tree_id) REFERENCES public.ability_trees(id) ON DELETE RESTRICT;

ALTER TABLE ONLY public.student_profiles
    ADD CONSTRAINT student_profiles_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_classroom_id_fkey FOREIGN KEY (classroom_id) REFERENCES public.classrooms(id) ON DELETE SET NULL;

ALTER TABLE public.ability_dimensions ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ability_levels ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ability_trees ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.classrooms ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.document_indexes ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.question_dataset_sources ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.student_ability_scores ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.student_profiles ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.students ENABLE ROW LEVEL SECURITY;
