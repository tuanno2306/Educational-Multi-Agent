CREATE TABLE public.users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  username text NOT NULL UNIQUE,
  password_hash text NOT NULL,
  full_name text NOT NULL,
  role text NOT NULL,
  student_id uuid UNIQUE REFERENCES public.students(id) ON DELETE CASCADE,
  is_active boolean NOT NULL DEFAULT true,
  must_change_password boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT users_username_check CHECK (username ~ '^[a-z0-9][a-z0-9._-]{2,63}$'),
  CONSTRAINT users_full_name_check CHECK (char_length(btrim(full_name)) BETWEEN 1 AND 160),
  CONSTRAINT users_role_check CHECK (role IN ('admin', 'teacher', 'student')),
  CONSTRAINT users_student_link_check CHECK ((role = 'student') = (student_id IS NOT NULL))
);

CREATE TABLE public.sessions (
  token_hash text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  CONSTRAINT sessions_token_hash_check CHECK (token_hash ~ '^[0-9a-f]{64}$')
);

CREATE INDEX idx_sessions_user_id ON public.sessions (user_id);
CREATE INDEX idx_sessions_expires_at ON public.sessions (expires_at);

ALTER TABLE public.classrooms
  ADD CONSTRAINT classrooms_teacher_id_fkey
  FOREIGN KEY (teacher_id) REFERENCES public.users(id) ON DELETE SET NULL;

ALTER TABLE public.documents
  ADD COLUMN uploaded_by uuid REFERENCES public.users(id) ON DELETE SET NULL;

CREATE INDEX idx_documents_uploaded_by ON public.documents (uploaded_by);

-- Bật RLS không kèm policy để khóa truy cập trực tiếp qua Data API; backend kết nối bằng chủ bảng nên vẫn thao tác bình thường.
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sessions ENABLE ROW LEVEL SECURITY;
