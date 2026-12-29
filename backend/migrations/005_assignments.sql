CREATE TABLE public.assignments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  classroom_id uuid NOT NULL REFERENCES public.classrooms(id) ON DELETE CASCADE,
  created_by uuid REFERENCES public.users(id) ON DELETE SET NULL,
  kind text NOT NULL,
  title text NOT NULL,
  instructions text,
  due_at timestamptz,
  review_id uuid REFERENCES public.practice_reviews(id) ON DELETE SET NULL,
  version_id text,
  paper jsonb,
  exam_key text,
  answer_key_key text,
  document_ids uuid[] NOT NULL DEFAULT '{}',
  parsed_questions jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT assignments_kind_check CHECK (kind IN ('practice', 'exam')),
  CONSTRAINT assignments_title_check CHECK (char_length(btrim(title)) BETWEEN 1 AND 200),
  CONSTRAINT assignments_content_check CHECK (
    (kind = 'practice' AND paper IS NOT NULL)
    OR (kind = 'exam' AND exam_key IS NOT NULL)
  )
);

CREATE INDEX idx_assignments_classroom_created
  ON public.assignments (classroom_id, created_at DESC);
CREATE INDEX idx_assignments_created_by
  ON public.assignments (created_by);
CREATE UNIQUE INDEX uq_assignments_practice_review_version
  ON public.assignments (review_id, version_id)
  WHERE kind = 'practice' AND review_id IS NOT NULL;

CREATE TABLE public.submissions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  assignment_id uuid NOT NULL REFERENCES public.assignments(id) ON DELETE CASCADE,
  student_id uuid NOT NULL REFERENCES public.students(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'assigned',
  mode text,
  answers jsonb NOT NULL DEFAULT '{}'::jsonb,
  file_key text,
  result jsonb,
  score numeric(4,2),
  teacher_comment text,
  error text,
  attempts integer NOT NULL DEFAULT 0,
  submitted_at timestamptz,
  grading_started_at timestamptz,
  graded_at timestamptz,
  published_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT submissions_assignment_student_key UNIQUE (assignment_id, student_id),
  CONSTRAINT submissions_status_check CHECK (
    status IN ('assigned', 'in_progress', 'submitted', 'grading', 'graded', 'published', 'failed')
  ),
  CONSTRAINT submissions_mode_check CHECK (mode IN ('online', 'paper')),
  CONSTRAINT submissions_answers_check CHECK (jsonb_typeof(answers) = 'object'),
  CONSTRAINT submissions_score_check CHECK (score BETWEEN 0 AND 10),
  CONSTRAINT submissions_attempts_check CHECK (attempts >= 0),
  CONSTRAINT submissions_submitted_check CHECK (
    status NOT IN ('submitted', 'grading', 'graded', 'published', 'failed')
    OR (mode IS NOT NULL AND submitted_at IS NOT NULL)
  ),
  CONSTRAINT submissions_published_check CHECK (
    status <> 'published'
    OR (published_at IS NOT NULL AND result IS NOT NULL)
  )
);

CREATE INDEX idx_submissions_student_id
  ON public.submissions (student_id);
CREATE INDEX idx_submissions_submitted_at
  ON public.submissions (submitted_at)
  WHERE status = 'submitted';

ALTER TABLE public.assessment_results
  ADD COLUMN submission_id uuid UNIQUE REFERENCES public.submissions(id) ON DELETE SET NULL;

-- Bật RLS không kèm policy để khóa truy cập trực tiếp qua Data API; backend kết nối bằng chủ bảng nên vẫn thao tác bình thường.
ALTER TABLE public.assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.submissions ENABLE ROW LEVEL SECURITY;
