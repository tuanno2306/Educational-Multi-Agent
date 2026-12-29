CREATE TABLE public.ability_proposals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  profile_id uuid NOT NULL REFERENCES public.student_profiles(id) ON DELETE CASCADE,
  submission_id uuid NOT NULL UNIQUE REFERENCES public.submissions(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'pending',
  changes jsonb NOT NULL,
  summary text,
  decided_by uuid REFERENCES public.users(id) ON DELETE SET NULL,
  decided_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ability_proposals_status_check CHECK (status IN ('pending', 'accepted', 'dismissed')),
  CONSTRAINT ability_proposals_changes_check CHECK (jsonb_typeof(changes) = 'array'),
  CONSTRAINT ability_proposals_decided_check CHECK ((status = 'pending') = (decided_at IS NULL))
);

CREATE INDEX idx_ability_proposals_profile_status
  ON public.ability_proposals (profile_id, status);
CREATE INDEX idx_ability_proposals_decided_by
  ON public.ability_proposals (decided_by);

CREATE TABLE public.ability_score_history (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  profile_id uuid NOT NULL REFERENCES public.student_profiles(id) ON DELETE CASCADE,
  scores jsonb NOT NULL,
  total_score numeric(5,2),
  source text NOT NULL,
  changed_by uuid REFERENCES public.users(id) ON DELETE SET NULL,
  proposal_id uuid REFERENCES public.ability_proposals(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ability_score_history_source_check CHECK (source IN ('initial', 'teacher', 'proposal')),
  CONSTRAINT ability_score_history_scores_check CHECK (jsonb_typeof(scores) = 'object')
);

CREATE INDEX idx_ability_score_history_profile_created
  ON public.ability_score_history (profile_id, created_at);
CREATE INDEX idx_ability_score_history_changed_by
  ON public.ability_score_history (changed_by);
CREATE INDEX idx_ability_score_history_proposal_id
  ON public.ability_score_history (proposal_id);

INSERT INTO public.ability_score_history (profile_id, scores, total_score, source, created_at)
SELECT sp.id,
       s.scores,
       sp.current_total_score,
       'initial',
       sp.updated_at
FROM public.student_profiles sp
JOIN (
  SELECT sas.student_profile_id,
         jsonb_object_agg(ad.code, sas.score) AS scores
  FROM public.student_ability_scores sas
  JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
  GROUP BY sas.student_profile_id
) s ON s.student_profile_id = sp.id;

-- Bật RLS không kèm policy để khóa truy cập trực tiếp qua Data API; backend kết nối bằng chủ bảng nên vẫn thao tác bình thường.
ALTER TABLE public.ability_proposals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ability_score_history ENABLE ROW LEVEL SECURITY;
