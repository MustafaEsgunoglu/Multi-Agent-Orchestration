# LİSANS BİTİRME PROJESİ — ARA DÖNEM ÖN RAPORU

---

## Proje Künyesi

| Alan | Bilgi |
|---|---|
| Üniversite | Fatih Sultan Mehmet Vakıf Üniversitesi |
| Bölüm | Bilgisayar Mühendisliği Bölümü |
| Yarıyıl | 7. Yarıyıl (2026–2027 Güz) |
| Projenin Adı | Çoklu Ajan Orkestrasyonu |
| Öğrenciler | Ilkhambek Mavlyudov (2221221373)<br>Muhammed Emin Öz (2221221033)<br>Mustafa Eşgünoğlu (2321021028) |
| Danışman | Dr. Öğr. Üyesi Cumali Türkmenoğlu |
| Tarih | 15/12/2026 |

---

## 1. Problem Tanımı ve Projenin Amacı

Problem: Kurumsal bilgi dağınık belgelerde bulunduğundan kullanıcılar, özellikle birden fazla bilginin ilişkilendirilmesini gerektiren sorularda doğru cevaba ulaşamamaktadır. Tek modelli sohbet botları bu sorularda halüsinasyon üretmektedir. Bu proje, uzmanlaşmış ajanları RAG ve GraphRAG ile birleştiren bir orkestrasyon katmanı geliştirerek bu sorunu bir üniversite bölümü senaryosunda çözmeyi ve mevcut yaklaşımlarla ölçülebilir biçimde karşılaştırmayı amaçlamaktadır.

Amaç: Farklı uzmanlık alanlarına sahip yapay zekâ ajanlarının tek bir iş akışı içerisinde koordineli, ölçeklenebilir ve otonom biçimde çalışmasını sağlayan bir Çoklu Ajan Orkestrasyonu platformu geliştirmektir. Sistem; kurumsal ve kullanıcıya özel bilgi kaynaklarını vektörleştirme, RAG ve GraphRAG teknikleriyle anlamlandırarak yüksek doğruluklu yanıtlar üretmeyi; oluşturulan ajan tabanlı akışları WhatsApp, Telegram ve API istemcileri üzerinden son kullanıcıların erişimine sunmayı hedeflemektedir.

---

## 2. Öneri Kapsamındaki Bileşenler ve İlerleme Durumu

### 2.1. Modüler Ajan Düğümleri ve Görsel İş Akışı Yönetimi

Öneri formunda n8n ve Langflow altyapılarının araştırılmasıyla hedeflenen görsel iş akışı ve modüler ajan düğümleri, Next.js 15 + React Flow ön yüzü ve FastAPI + LangGraph arka ucu ile 7 düğüm tipli (`start`, `end`, `supervisor`, `agent`, `tool`, `router`, `human_approval`) yapı olarak geliştirilmiştir.

### 2.2. Belge İşleme, Vektörleştirme ve Standart RAG

PyMuPDF (`fitz`) belge ayrıştırma, özyinelemeli metin parçalama, LiteLLM API gömme (`text-embedding-3-small`), PostgreSQL `pgvector` kosinüs benzerliği araması ve Celery/Redis asenkron belge işleme boru hattı geliştirilmiştir.

### 2.3. Görev Yönlendirme, Bağlam Paylaşımı ve Araç Çağırma

`Supervisor` ve `Router` düğümleri ile görev yönlendirme, `WorkflowState` üzerinden bağlam paylaşımı, MCP (SSE ve stdio) istemcisi ve OpenAPI/Swagger-to-Tool dinamik araç dönüştürücü geliştirilmiştir.

### 2.4. REST API İstemci Erişimi

FastAPI `/api/v1` REST uç noktaları ve gerçek zamanlı SSE (Server-Sent Events) yürütme akışı geliştirilmiştir.

### 2.5. GraphRAG Mimarisi Entegrasyonu

Varlıklar arası ilişkileri yakalayabilen GraphRAG mimarisi henüz kod tabanına eklenmemiş olup ikinci aşamada geliştirilecektir.

### 2.6. WhatsApp ve Telegram İstemci Entegrasyonları

WhatsApp ve Telegram istemci bağlantıları henüz kod tabanına eklenmemiş olup mevcut REST API ve orkestrasyon katmanı üzerine eklenecektir.

### 2.7. Üniversite Bölümü Senaryosunda Test ve Karşılaştırmalı Değerlendirme

Doğruluk, yanıt süresi ve kararlılık ölçütlerine göre gerçek zamanlı test ve mevcut yaklaşımlarla karşılaştırmalı değerlendirme ikinci aşamada yapılacaktır.

---

## 3. Sistem Mimarisi ve Teknoloji Yığını

Mevcut platform, `AGENTS.MD` mimari dokümanında tanımlanan kurallara uygun olarak çok kiracılı (multi-tenant) ve düşük bellek (<1 GB RAM) hedefli bir yapıda geliştirilmiştir.

### 3.1. Kullanılan Teknoloji Yığını

| Katman | Teknoloji / Kütüphane |
|---|---|
| Ön Yüz (Frontend) | Next.js 15 (`^15.2.0`, App Router), React 19, TypeScript (Strict), Tailwind CSS, React Flow (`@xyflow/react ^12.4.0`), Zustand (`^5.0.0`), Zod (`^3.24.0`), Lucide Icons |
| Arka Uç (Backend API) | Python 3.12+, FastAPI (async), Pydantic v2, SQLAlchemy 2.0 (async / `asyncpg`), Alembic |
| Orkestrasyon Motoru | LangGraph (`StateGraph`, `MemorySaver`), LiteLLM Python SDK (in-process) |
| Veritabanı ve Vektör Deposu | PostgreSQL 16 + `pgvector` (1536 boyutlu vektör) + Row-Level Security (RLS); yerel geliştirmede Docker (`pgvector/pgvector:pg16`), bulut uyumlu (Supabase) |
| Arka Plan İşçileri | Celery 5.4 + Redis (`redis:7-alpine`) |
| Belge İşleme (RAG) | PyMuPDF (`fitz`), özyinelemeli metin parçalama, LiteLLM API gömme |
| Güvenlik | `PyJWT`, `bcrypt`, `cryptography` (AES-256-GCM) |

### 3.2. Temel Mimari ve Güvenlik Kuralları

1. Çok Kiracılı İzolasyon (PostgreSQL RLS): Müşteri verisi içeren 8 tabloda (`workspaces`, `api_keys`, `workflows`, `execution_runs`, `run_steps`, `knowledge_documents`, `document_chunks`, `mcp_servers`) `ENABLE ROW LEVEL SECURITY` ve `FORCE ROW LEVEL SECURITY` tanımlanmıştır. Her veritabanı oturumunda işlem-yerel `set_config('app.current_tenant_id', ..., true)` çağrısı yapılır.
2. Şifreli Gizli Anahtar Saklama: Kullanıcılara ait BYOK LLM API anahtarları ve MCP yetkilendirme başlıkları `MASTER_ENCRYPTION_KEY` ile AES-256-GCM kullanılarak şifrelenir ve kiracı kimliği (`tenant_id`) AAD (Additional Authenticated Data) olarak bağlanır.
3. Düşük RAM Kısıtı (<1 GB): Ağır yerel ML/OCR kütüphaneleri yerine PyMuPDF (`fitz`) ve API tabanlı gömme kullanılır; ayrı bir vektör veritabanı yerine PostgreSQL + `pgvector` kullanılır.
4. Yürütme Güvenliği: Derlenen her LangGraph akışında `recursion_limit` (varsayılan `25`, üst sınır `50`) ve isteğe bağlı `max_cost_usd` maliyet sınırı uygulanır.
5. Tek Doğruluk Kaynağı (`WorkflowDefinition`): React Flow ön yüzü (Zod), AI Copilot ve LangGraph arka uç derleyicisi (Pydantic v2) aynı kanonik JSON şemasını (`schema_version: "1.0"`) kullanır.

---

## 4. Şimdiye Kadar Geliştirilen Modüller

### 4.1. Veritabanı Modelleri ve Migrasyon (`backend/app/db/`)

- `models.py` içinde 10 SQLAlchemy modeli tanımlanmıştır: `Tenant`, `Workspace`, `User`, `ApiKey`, `Workflow`, `ExecutionRun`, `RunStep`, `KnowledgeDocument`, `DocumentChunk`, `McpServer`.
- `alembic/versions/0001_initial_schema_with_rls.py` ile ilk şema ve 8 tablo için RLS politikaları oluşturulmuştur.
- `rls.py` modülü `get_tenant_db` bağımlılığı ile JWT'den doğrulanan `tenant_id` değerini her işlemde PostgreSQL oturumuna bağlar.

### 4.2. Kanonik İş Akışı Şeması (`backend/app/schemas/workflow.py`, `frontend/src/schemas/workflow.ts`)

- 7 düğüm tipi tanımlanmıştır: `start`, `end`, `supervisor` (`llm_router` / `round_robin`), `agent` (sistem istemi, model/sağlayıcı, RAG ve MCP ayarları, yapılandırılmış çıktı şeması), `tool` (`mcp`, `openapi`, `rag`, `http`), `router` (`llm` / `expression`) ve `human_approval` (`approve`, `reject`, `edit`).
- `validate_graph_integrity` doğrulayıcısı; tam olarak bir `start` ve en az bir `end` düğümü bulunmasını, benzersiz düğüm/kenar kimliklerini, kendi üzerine döngü (self-loop) ve tanımsız hedef/kaynak kenar olmamasını, ayrıca `SupervisorNode` tarafından yönetilen düğümlerin geçerliliğini kontrol eder.

### 4.3. Dinamik LangGraph Derleyicisi ve Yürütme Motoru (`backend/app/engine/`)

- `compiler.py` ve `nodes.py`, `WorkflowDefinition` JSON tanımını çalışma zamanında LangGraph `StateGraph` yapısına derler.
- `llm.py` üzerinde LiteLLM SDK ile `openai`, `anthropic`, `google`, `groq`, `mistral`, `openrouter`, `deepseek` ve `custom` sağlayıcıları desteklenir.
- `human_approval` düğümlerinde akış `waiting_for_approval` durumunda duraklatılır ve `Command(resume=...)` ile devam ettirilir (şu an geliştirme/yerel kullanım için `MemorySaver` aktiftir).
- `astream_events` metodu gerçek zamanlı SSE olayları (`run_started`, `node_completed`, `human_approval_required`, `run_completed`, `run_failed`) üretir.
- Her düğüm adımında `prompt_tokens`, `completion_tokens`, `estimated_cost_usd` ve `latency_ms` metrikleri hesaplanarak `execution_runs` ve `run_steps` tablolarına kaydedilir.

### 4.4. RAG Boru Hattı ve Asenkron Görevler (`backend/app/rag/`, `backend/app/workers/`)

- `parser.py`: PyMuPDF (`fitz`) ile PDF ve UTF-8 düz metin/Markdown belgelerinden metin ve sayfa sayısı çıkarır.
- `chunker.py`: `("\n\n", "\n", ". ", " ", "")` ayırıcılarıyla özyinelemeli örtüşen metin parçalama (`chunk_size=1000`, `chunk_overlap=150`) yapar.
- `retriever.py`: LiteLLM API (`text-embedding-3-small`) ile gömme üretir ve `pgvector` `cosine_distance` sorgusuyla `tenant_id` + `workspace_id` kapsamlı `top_k` benzer parça döndürür.
- `workers/tasks.py`: Celery + Redis üzerinde `orchestrator.ingest_document` ve `orchestrator.execute_workflow_async` görevlerini `set_tenant_context` ile çalıştırır.

### 4.5. MCP İstemcisi, OpenAPI-to-Tool ve AI Copilot (`backend/app/engine/`)

- `mcp_client.py`: SSE ve stdio aktarım protokolleriyle MCP sunucularından araç listeleme/çağırma ve OpenAPI 3.x / Swagger 2.x spesifikasyonlarını dinamik `DynamicToolSpec` araçlarına dönüştürme işlevlerini içerir.
- `copilot.py`: Doğal dil hedeflerinden `WorkflowDefinition` JSON üretir; Pydantic doğrulama hatası oluştuğunda hata mesajını modele geri vererek en fazla 2 yeniden deneme (`max_retries=2`) ile geçerli şema elde etmeye çalışır.

### 4.6. REST API Uç Noktaları (`backend/app/api/v1/`)

- `auth.py`: `/register`, `/login`, `/me`
- `api_keys.py`: BYOK anahtar ekleme, listeleme, silme
- `workflows.py`: `/schema`, `/validate` ve iş akışı CRUD uç noktaları
- `executions.py`: `/workflows/{workflow_id}/execute`, `/workflows/{workflow_id}/stream`, `/runs/{run_id}/resume`, `/runs`, `/runs/{run_id}` ve geliştirme amaçlı `/workflows/stream-dev`, `/workflows/resume-dev`
- `rag.py`: belge yükleme, `/documents`, `/search`
- `mcp.py`: `/mcp-servers` (ekleme, listeleme, silme), `/openapi/preview-tools`
- `copilot.py`: `/generate`, `/generate-dev`

### 4.7. Ön Yüz Görsel Stüdyosu (`frontend/src/`)

- Dashboard (`/`): Hazır şablonlar (Customer Support Multi-Agent Flow, Document Analysis & Synthesis) ve kayıtlı iş akışlarının listelenmesi/silinmesi.
- Kimlik Doğrulama (`/auth`): Kullanıcı kayıt ve giriş ekranı.
- Görsel Stüdyo (`/studio/[workflowId]`): `WorkflowCanvas`, `WorkflowNodeCard`, `NodeInspector`, `CopilotSidebar` ve `HumanApprovalModal` bileşenleri; durum yönetimi için Zustand (`workflowStore.ts`).
- Çalıştırma Geçmişi (`/runs`): Geçmiş çalıştırmaların durum, token ve maliyet bilgilerinin görüntülenmesi.

---

## 5. Doğrulama ve Otomatik Test Sonuçları

Mevcut kod tabanı üzerinde çalıştırılan otomatik doğrulama sonuçları aşağıdadır:

| Test / Kontrol | Kapsam | Sonuç |
|---|---|---|
| `backend/tests/test_api_and_rls.py` | Sağlık uç noktası, şema/doğrulama uç noktaları, yetkisiz erişim reddi, 8 tablo için RLS SQL üretimi | 4 / 4 Geçti |
| `backend/tests/test_crypto.py` | AES-256-GCM şifreleme/çözme, nonce benzersizliği, hex anahtar, çapraz kiracı AAD reddi, değiştirilmiş metin reddi, maskeleme | 6 / 6 Geçti |
| `backend/tests/test_engine_compiler.py` | Token/maliyet takibi, Supervisor yönlendirmesi, ifade Router dallanması, HITL kesme/düzenleyerek devam, `max_cost_usd` ve `recursion_limit` durdurma, SSE akışı | 7 / 7 Geçti |
| `backend/tests/test_phase3_rag_mcp_copilot.py` | PyMuPDF + chunking, OpenAPI dönüşümü/çağrımı, MCP SSE istemcisi, Copilot şema onarımı, OpenAPI önizleme ve Celery görev kaydı | 5 / 5 Geçti |
| `backend/tests/test_security.py` | `bcrypt` parola özetleme/doğrulama, JWT `tenant_id`/`workspace_id` aktarımı, süresi dolmuş ve değiştirilmiş JWT reddi | 4 / 4 Geçti |
| `backend/tests/test_workflow_schema.py` | Geçerli graf ayrıştırma, `recursion_limit > 50`, dangling edge, yinelenen ID, eksik `start` ve self-loop reddi | 6 / 6 Geçti |
| Backend Toplam (`pytest`) | Python 3.12.13 / Pytest 9.2.0 — 5.58 saniye | 32 / 32 Geçti |
| Frontend Tip Denetimi (`npm run typecheck`) | `tsc --noEmit` | 0 Hata |

---

## 6. Kalan Çalışmalar

Proje öneri formundaki hedeflerin tamamlanması ve mevcut altyapının üretime hazırlanması için sonraki aşamada aşağıdaki çalışmalar yapılacaktır:

1. GraphRAG Mimarisi Entegrasyonu: Standart RAG'a ek olarak varlıklar arası ilişkileri yakalayabilen GraphRAG yapısının sisteme entegre edilmesi.
2. WhatsApp ve Telegram İstemci Entegrasyonu: Oluşturulan çoklu ajan iş akışlarının mevcut REST API'ye ek olarak WhatsApp ve Telegram istemcileri üzerinden erişilebilir hâle getirilmesi.
3. Üniversite Bölümü Senaryosunda Gerçek Zamanlı Test ve Değerlendirme: Geliştirilen orkestrasyon katmanının bir üniversite bölümü senaryosunda doğruluk, yanıt süresi ve kararlılık ölçütlerine göre test edilmesi ve mevcut yaklaşımlarla ölçülebilir biçimde karşılaştırılması.
4. Kalıcı Checkpoint ve Gözlemlenebilirlik Tamamlaması: Şu an geliştirme ortamında kullanılan `MemorySaver` yerine PostgreSQL tabanlı kalıcı checkpointer (`AsyncPostgresSaver`) entegrasyonunun yapılması ve `config.py` içinde yapılandırma alanları tanımlanan Langfuse Cloud gözlemlenebilirlik entegrasyonunun bağlanması.
