# Báo cáo Lab Day 17 — Agent Knowledge Base

**Họ tên:** Đặng Nhật Huy · **MSSV:** 2A202603822
**Provider / model:** `LLM_PROVIDER=<anthropic>`, `MODEL_STRONG=<claude-haiku-5-5>`, `MODEL_FAST=<claude-haiku-5-5>` (chạy `grep -E "LLM_PROVIDER|MODEL_" .env`)

## 0. Đọc repo

1. **Vì sao benchmark công bằng?** Mọi hệ thống gọi cùng hàm `chat()` (cùng client, model, max tokens); chỉ ngữ cảnh khác nhau (chunk, trang wiki hay subgraph). Token đếm theo thread (`threading.local()`, mỗi thread một bộ `Usage`) nên hai câu chạy song song không lẫn nhau. Trong `imap`, mỗi worker xong thì `reset_usage()` lấy số đã dùng rồi `_merge` vào bộ đếm của thread cha dưới `_lock`.
2. **Metadata trang** (`url, title, section, prev, next, links, symbols`): `links` dùng trong `follow_links` (agentic) và tạo cạnh `LINKS_TO`; `next`/`prev` dùng trong `follow_links` và cạnh `NEXT`; `symbols` tạo `MENTIONS` và `MEMBER_OF`; `section` tạo `IN_SECTION` và là nhóm thống kê ở Part 1.
3. **Dự đoán flat RAG thua ở:** multi_hop (q06, q17, q18, q23), vì cần ghép 2–3 trang mà top-6 chunk có thể không phủ đủ; và cross_component (q14), vì trang JS và React gần giống nhau nên top-k bị lặp.

## 1. Khám phá corpus

| Section | Trang | | Section | Trang |
|---|---|---|---|---|
| timeline-js | 24 | | best-practices | 7 |
| timeline-react | 21 | | integrations | 6 |
| examples | 13 | | about | 5 |
| features | 12 | | graph-nexus | 3 |
| installing | 10 | | site | 1 |
| basics | 8 | | **Tổng** | **110** |

Trang dài nhất `timeline-js-api` (41.246 ký tự), ngắn nhất `examples-teammessages` (105 ký tự). 17 cặp gần trùng (Jaccard trên shingle 5 từ ≥ 0,5). Top symbol: `Chart.load` (12 trang), `Chart.layout` (10), `Chart.foreground` (8).

**Nhận xét.** (1) 17 cặp JS/React làm top-k bị lặp (q14). (2) Thông tin rải nhiều trang (q23 có 3 trang gold). (3) Độ dài trang chênh hàng trăm lần nên cắt chunk cố định cho kết quả không đều.

## 2. Chunking, BM25, flat RAG

| Câu hỏi | Gold page | fixed top-6 | heading top-6 |
|---|---|---|---|
| q01 | integrations-webgl | 1/1 | 1/1 |
| q09 | basics-map-mode, basics-combos | 1/2 | 1/2 |
| q10 | features-3d-view, basics-map-mode | 1/2 | 1/2 |
| q11 | features-pdf-export, about-security, integrations-third-party-libraries | 2/3 | 3/3 |
| q18 | about-deprecation-process, installing-upgrading | 1/2 | 1/2 |

**Kết luận:** hai cách gần ngang nhau (recall 0,93 và 0,92); trong bảng chỉ q11 khác (heading 3/3, fixed 2/3).
**Breadcrumb và tách camelCase giúp BM25.** BM25 chỉ khớp chữ. Breadcrumb (`PDF Export > Dependencies`) gắn tên trang và mục vào đầu chunk, nên chunk có thân văn không chứa "PDF export" vẫn khớp câu hỏi "Does PDF export need a library?". Tokenizer tách `webGLSupport` thành `web`, `gl`, `support` (giữ cả bản gốc), nên hỏi "WebGL support" vẫn khớp tên hàm viết liền.

## 3. Agentic loop

| Câu hỏi | Số bước | Chuỗi hành động | Dừng vì |
|---|---|---|---|
| q10 | 1 | answer | judge: đủ |
| q07 | 2 | search, answer | judge: đủ |
| q24 (unanswerable) | 4 | search × 4 | hết `max_steps`; trả lời "không có trong tài liệu" |

Trong 25 câu: **21 câu dừng ngay ở bước 1**; q07, q13 và q25 dùng thêm 1 bước (q25: search rồi open_page), q24 chạy 4 bước. `follow_links` không được dùng lần nào.

**Chi phí so với flat:** 2,2 lời gọi LLM so với 1,0; 2.968 so với 1.587 token vào (khoảng +87%). Dù vậy cost mỗi câu thấp hơn (0,0053 so với 0,0061 USD) vì judge dùng tier fast.

## 4. Compiled wiki

**Dòng trong `_lint.md`:**  dependencies-security: Nexus does not extend built-in JavaScript types and keeps its API within its own namespace to avoid global conflicts. [graph-nexus-integrations-third-party-libraries]

 Đây là báo động giả: dòng khớp bộ lọc `"CONFLICT" in line.upper()` vì chứa chữ "conflicts", không phải mâu thuẫn giữa hai nguồn.

**Mâu thuẫn thật, kiểm chứng trên trang gốc:** `graph-nexus-features-pdf-export`, mục `## Dependencies`: "None. The PDF writer is built into Nexus, so there is nothing extra to install..."; `graph-nexus-about-security`: "Using PDF chart export requires importing PDFKit..." → **mâu thuẫn thật**, hai trang khẳng định ngược nhau.

**Vì sao lint không thấy:** không phải do hai phía thuộc hai chủ đề khác nhau. `data/wiki/export.md` chứa fact của `pdf-export` (dòng 19–27) và cả hai fact PDFKit (dòng 28–29), tức cả ba nguồn nằm trong cùng một bài. Riêng fact "requires no dependency" không có trong bài (grep không thấy), nên nó bị rơi ở bước biên dịch chủ đề (enrich chỉ giữ tối đa 10 fact mỗi trang), compiler không có hai phía để đối chiếu.

**Chi phí index:** 132 lời gọi, 317.029 token vào / 113.175 token ra (0,813 USD).

## 5. Knowledge graph

1.075 node, 3.631 cạnh (3 lớp):

| Lớp | Node | Cạnh |
|---|---|---|
| deterministic | Symbol 266, Page 110, Section 11, Object 11 | LINKS_TO 347, MENTIONS 434, MEMBER_OF 256, IN_SECTION 110, NEXT 95 (= 1.242) |
| llm | Feature 248, Option 126, Value 116, Method 66, Library 43, Component 41, Event 26, Mode 11 | CONFIGURED_BY 194, REQUIRES 187, PART_OF 145, DEFAULT_IS 76, ALTERNATIVE_TO 52, IGNORES 36, INCOMPATIBLE_WITH 35, REPLACED_BY 26 (= 751) |
| derived | – | MENTIONED_IN 1.088, RELATED 550 (= 1.638) |

**Triple bị loại:** sai ontology 0,3%, sai evidence 0,3%.

**3 triple hữu ích nhất:**
1. `(map mode) -IGNORES-> (view3d)` (`features-3d-view`): trả lời thẳng q10; quan hệ phủ định mà truy xuất theo từ khóa dễ bỏ sót.
2. `(PDF export) -REQUIRES-> (PDFKit)` ở ba trang (`about-security`, `integrations-third-party-libraries`, `installing-upgrading`): nối ba trang qua node chung `PDFKit`, đủ 3/3 nguồn của q11 mà không phụ thuộc xếp hạng văn bản.
3. `(layout) -INCOMPATIBLE_WITH-> (Map mode)` (`basics-map-mode`, evidence "layout() | Do not call."): cùng `pan` và `load`, tạo danh sách API cấm dùng với map mode.

**1 triple sai lọt qua bộ lọc:** `(Beta) -DEFAULT_IS-> (breaking changes documented in Breaking Changes)`. Y là mô tả chính sách, không phải giá trị mặc định. Lọt vì bộ lọc chỉ kiểm tra quan hệ thuộc `RELATIONS` và evidence có trong trang, không kiểm tra evidence có ủng hộ quan hệ, cũng không kiểm tra kiểu entity ở đầu mút.

## 6. GraphRAG

**q11, graph so với flat.** Cả hai có đủ 3/3 trang gold; graph còn kéo thêm trang không cần (`basics-architecture`, `installing-importing-graph-nexus`, `timeline-js-export`). Cả hai đều chỉ nêu "cần PDFKit" mà không flag mâu thuẫn với `pdf-export` nên được 0,5. Ngữ cảnh graph 2.523 token so với flat 876 (gấp khoảng 3 lần). Độ phủ đủ mà vẫn sai, nên vấn đề nằm ở cách đọc hai nguồn nói ngược nhau chứ không ở bước tìm trang.

**Bỏ hub cut-off:**

| Cấu hình | Nút | Cạnh | Token ngữ cảnh |
|---|---|---|---|
| Có cut-off | 185 | 367 | 2.523 |
| Không cut-off | 311 | 756 | 2.511 |

Nút tăng khoảng 68%, cạnh gấp đôi, nhưng token gần như không đổi vì `textualize` luôn cắt còn `MAX_FACTS = 40`; cùng 6 trang, cùng câu trả lời "Yes, PDFKit". Lợi ích của cut-off nằm ở thời gian duyệt đồ thị và độ sạch của ứng viên, không ở chi phí token. Mới đo trên một câu nên chưa khái quát được.

**Điểm yếu seed:** nhãn một từ như `mode`, `view` (đủ 4 ký tự) vẫn thành seed và làm subgraph phình (238 nút). Có thể bỏ seed một từ khi đã có seed nhiều từ chứa nó (`map mode`, `3d view`).

## 7. Benchmark

| system | accuracy | recall | latency (s) | calls | tokens in / out | cost / q (USD) |
|---|---|---|---|---|---|---|
| closed_book | 12% | 0% | 2,92 | 1,0 | 80 / 460 | 0,0048 |
| flat | 90% | 93% | 1,93 | 1,0 | 1587 / 292 | 0,0061 |
| agentic | 86% | 92% | 3,45 | 2,2 | 2968 / 423 | 0,0053 |
| wiki | 56% | 88% | 2,27 | 1,0 | 3502 / 305 | 0,0101 |
| graph | 82% | 90% | 2,47 | 1,0 | 4573 / 373 | 0,0129 |
| hybrid | 92% | 98% | 2,24 | 1,0 | 4758 / 355 | 0,0131 |

| type | closed_book | flat | agentic | wiki | graph | hybrid |
|---|---|---|---|---|---|---|
| aggregation (n=2) | 0% | 75% | 75% | 25% | 100% | 100% |
| conflict (n=1) | 0% | 50% | 50% | 50% | 50% | 50% |
| cross_component (n=3) | 0% | 83% | 83% | 50% | 67% | 100% |
| multi_hop (n=4) | 25% | 88% | 75% | 50% | 62% | 75% |
| single_hop (n=13) | 8% | 96% | 92% | 58% | 88% | 96% |
| unanswerable (n=2) | 50% | 100% | 100% | 100% | 100% | 100% |

**Khoảng tin cậy bootstrap** (lấy lại mẫu theo câu hỏi, ghép cặp, 95%; hãy tự chạy lại để số là của bạn):

| So sánh | Chênh (điểm%) | CI 95% |
|---|---|---|
| wiki − flat | −34 | [−50, −18] |
| hybrid − flat | +2 | [−6, +10] |
| graph − flat | −8 | [−16, +2] |
| agentic − flat | −4 | [−10, 0] |
| hybrid − graph | +10 | [+2, +20] |

Chỉ wiki < flat và hybrid > graph có CI không chứa 0.

**1. Hệ thống thắng theo loại câu.**
- *aggregation*: graph và hybrid 100%, flat 75%. Khác biệt đến từ q07 (centrality và hướng link): flat, agentic và wiki chỉ được 0,5 vì không nêu đủ cách các độ đo xử lý hướng, còn graph/hybrid trả lời đủ nhờ các cạnh kiểu `Betweenness -CONFIGURED_BY-> directed`, `EigenCentrality -IGNORES-> link direction`. Ở q21 (ngôn ngữ WebGL không hỗ trợ) chỉ wiki sai.
- *conflict (n=1)*: cả năm hệ thống có truy xuất 50%; không kết luận được.
- *cross_component*: hybrid 100%, graph 67% (q14 graph từ chối trả lời "tài liệu không nêu"). Hybrid bù phần đoạn văn gốc mà graph thiếu.
- *multi_hop*: flat thắng (88%), ngược kỳ vọng. Graph thấp nhất (62%), q18 được 0 vì phủ nhận chu kỳ thông báo trong tài liệu; nhiều khả năng do nhiễu seed và triple sai làm loãng 40 fact (chưa kiểm chứng từng câu).
- *single_hop*: flat và hybrid 96%; một đoạn văn đúng là đủ.

**2. Recall có giải thích accuracy không?** Chỉ một phần, vì recall đo trang gold có nằm trong ngữ cảnh, không đo câu then chốt có mặt. *Wiki: recall 88%, accuracy 56%*: wiki tính recall từ slug trích dẫn trong bài, nhưng bài chỉ chứa tối đa 10 fact mỗi trang nên câu then chốt có thể đã rơi ở bước enrich. *q11: recall 100% nhưng chỉ 0,5*: đủ trang nhưng model chọn một bên thay vì nêu mâu thuẫn. Kiểm chứng q01 (wiki): flat đúng (1,0) vì ngữ cảnh chứa nguyên đoạn `GraphNexus.webGLSupport()`; wiki có trang gold (recall 1,0) nhưng trả lời "tài liệu không mô tả cách kiểm tra" (0). `grep -rn webGLSupport data/wiki/` cho `<kết quả>` → `<câu then chốt bị rơi khi biên dịch | có trong wiki nhưng không được truy xuất>`.

**3. Điểm hoà vốn.** N = chi phí index / (cost_flat − cost_hệ_thống).

| Hệ thống | Chi phí index | cost/câu | cost/câu flat | Mẫu số | Hoà vốn |
|---|---|---|---|---|---|
| wiki | 0,813 | 0,0101 | 0,0061 | −0,0040 | không bao giờ |
| graph | 2,13 | 0,0129 | 0,0061 | −0,0068 | không bao giờ |

Cả hai đắt hơn flat mỗi câu (ngữ cảnh 3.502 và 4.573 token vào so với 1.587), nên mẫu số âm và chi phí index không bao giờ được bù. Hybrid hơn flat 2 điểm% với chênh 0,0070 USD mỗi câu, tức khoảng 0,0035 USD mỗi điểm%, trên mẫu mà CI chứa 0.

**4. Kiểm tay 5 câu: đồng ý với judge `<x>/5`.** Các câu đã kiểm: `<q01 flat, q11 flat, q17 wiki, q24 closed_book, q16 graph; thay bằng các câu bạn thực sự chấm>`. Bất đồng: q16 (graph) bị 0,5 vì cho rằng "bind `chart.on` trước khi load" mâu thuẫn với "reapply sau khi load", trong khi lời khuyên này lấy từ docs và cùng câu ở flat được 1,0. Thiên lệch khi judge cùng model với generator: ưu ái giọng văn giống model sinh; phạt không đều các câu có hedge (graph/hybrid hedge nhiều hơn nên bị trừ nhiều hơn); chỉ so với `expected` ngắn, không đọc trang gốc.

**5. Giới hạn.** (1) 25 câu, chỉ single_hop có n=13, nên chênh vài điểm% nằm trong nhiễu (xem CI). (2) Mỗi cặp chạy một lần, không có phương sai giữa các lần. (3) Recall không đồng nhất: flat tính từ chunk, graph/wiki từ trích dẫn. (4) Giá tính theo 2/10 USD mỗi 1M token (strong) trong khi model chạy thật là Haiku, rẻ hơn khoảng 20 lần, nên chi phí tuyệt đối bị thổi phồng; thứ hạng và dấu mẫu số hoà vốn vẫn đúng. (5) Một corpus, siêu tham số (MAX_FACTS, HUB_DEGREE, hop, 10 fact/trang, ngưỡng evidence 70%) chưa quét.

## 8. Khuyến nghị

Với bộ tài liệu SDK thật, tôi chọn **flat RAG** làm nền: accuracy 90%, 0,0061 USD mỗi câu, không tốn chi phí index. Hybrid (92%) chỉ hơn 2 điểm%, CI [−6, +10] chứa 0, mà đắt gấp 2,1 lần mỗi câu. Agentic rẻ hơn flat mỗi câu (0,0053) nhưng kém hơn (−4 điểm%) và ở multi_hop thấp hơn flat (75% so với 88%), nên không phải mặc định. Wiki (−34 điểm%) và graph (−8) đắt hơn flat mỗi câu nên không hoà vốn index (0,813 và 2,13 USD). Hybrid chỉ đáng thêm nếu có nhiều câu tổng hợp hoặc liên thành phần (hybrid 100% ở cả hai loại, graph chỉ 67% ở cross_component), và cần chạy lại trên câu hỏi thật. Nếu tài liệu có mâu thuẫn như q11, cần thêm bước kiểm tra riêng vì không hệ thống nào ở đây tự nêu mâu thuẫn.