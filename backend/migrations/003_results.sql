CREATE TABLE public.practice_reviews (
  id uuid PRIMARY KEY,
  profile_id uuid NOT NULL REFERENCES public.student_profiles(id) ON DELETE CASCADE,
  created_by uuid REFERENCES public.users(id) ON DELETE SET NULL,
  approved_version_id text,
  data jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT practice_reviews_data_check CHECK (jsonb_typeof(data) = 'object')
);

CREATE INDEX idx_practice_reviews_profile_created
  ON public.practice_reviews (profile_id, created_at DESC);
CREATE INDEX idx_practice_reviews_created_by
  ON public.practice_reviews (created_by);

CREATE TABLE public.assessment_results (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL,
  profile_id uuid NOT NULL REFERENCES public.student_profiles(id) ON DELETE CASCADE,
  classroom_id uuid REFERENCES public.classrooms(id) ON DELETE SET NULL,
  created_by uuid REFERENCES public.users(id) ON DELETE SET NULL,
  source text NOT NULL DEFAULT 'upload',
  grading_mode text NOT NULL DEFAULT 'self',
  error text,
  assessment jsonb,
  parsed_questions jsonb,
  generation_plan jsonb,
  learning_profile jsonb,
  practice_config jsonb,
  materials jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT assessment_results_source_check CHECK (source IN ('upload', 'submission')),
  CONSTRAINT assessment_results_grading_mode_check CHECK (grading_mode IN ('self', 'answer_key')),
  CONSTRAINT assessment_results_run_profile_key UNIQUE (run_id, profile_id),
  CONSTRAINT assessment_results_outcome_check CHECK (assessment IS NOT NULL OR error IS NOT NULL)
);

CREATE INDEX idx_assessment_results_profile_created
  ON public.assessment_results (profile_id, created_at DESC);
CREATE INDEX idx_assessment_results_classroom_id
  ON public.assessment_results (classroom_id);
CREATE INDEX idx_assessment_results_created_by
  ON public.assessment_results (created_by);

-- Bật RLS không kèm policy để khóa truy cập trực tiếp qua Data API; backend kết nối bằng chủ bảng nên vẫn thao tác bình thường.
ALTER TABLE public.practice_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.assessment_results ENABLE ROW LEVEL SECURITY;
