-- Giáo viên kiểm tra câu hỏi máy đọc từ đề kiểm tra trước khi công bố kết quả.
ALTER TABLE public.assignments
  ADD COLUMN questions_reviewed_at timestamptz,
  ADD COLUMN questions_reviewed_by uuid REFERENCES public.users(id) ON DELETE SET NULL,
  ADD COLUMN questions_error text;

CREATE INDEX idx_assignments_questions_reviewed_by
  ON public.assignments (questions_reviewed_by);

-- Đề đã có kết quả công bố thì giáo viên đã dùng rồi, không bắt xác nhận lại.
UPDATE public.assignments a
SET questions_reviewed_at = now()
WHERE a.kind = 'exam'
  AND EXISTS (
    SELECT 1 FROM public.submissions sub
    WHERE sub.assignment_id = a.id AND sub.status = 'published'
  );
