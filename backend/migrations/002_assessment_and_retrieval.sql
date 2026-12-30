-- Không lưu bài làm, kết quả đánh giá hay lịch sử cập nhật điểm trong giai đoạn demo.
-- Theo dõi chỉ mục cho học liệu lưu trong Supabase; Qdrant chứa các vector.
CREATE TABLE IF NOT EXISTS public.document_indexes (
    document_id uuid PRIMARY KEY REFERENCES public.documents(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'indexing', 'ready', 'failed')),
    collection_name text NOT NULL,
    embedding_model text NOT NULL,
    chunk_count integer NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
    error_message text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Một nguồn dataset có thể được index riêng cho Generator sau này.
CREATE TABLE IF NOT EXISTS public.question_dataset_sources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    source_uri text,
    storage_path text,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'indexing', 'ready', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.document_indexes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.question_dataset_sources ENABLE ROW LEVEL SECURITY;
