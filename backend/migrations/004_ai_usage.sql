CREATE TABLE public.ai_usage (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now(),
  user_id uuid REFERENCES public.users(id) ON DELETE SET NULL,
  feature text NOT NULL,
  model text NOT NULL,
  status text NOT NULL,
  prompt_tokens integer NOT NULL DEFAULT 0,
  completion_tokens integer NOT NULL DEFAULT 0,
  total_tokens integer NOT NULL DEFAULT 0,
  attempts integer NOT NULL DEFAULT 1,
  CONSTRAINT ai_usage_status_check CHECK (status IN ('ok', 'error')),
  CONSTRAINT ai_usage_prompt_tokens_check CHECK (prompt_tokens >= 0),
  CONSTRAINT ai_usage_completion_tokens_check CHECK (completion_tokens >= 0),
  CONSTRAINT ai_usage_total_tokens_check CHECK (total_tokens >= 0),
  CONSTRAINT ai_usage_attempts_check CHECK (attempts >= 1)
);

CREATE INDEX idx_ai_usage_created_at
  ON public.ai_usage (created_at);
CREATE INDEX idx_ai_usage_user_created_at
  ON public.ai_usage (user_id, created_at);

-- Bật RLS không kèm policy để khóa truy cập trực tiếp qua Data API; backend kết nối bằng chủ bảng nên vẫn thao tác bình thường.
ALTER TABLE public.ai_usage ENABLE ROW LEVEL SECURITY;
