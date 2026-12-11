# Kế hoạch sửa lỗi trước khi nâng cấp `tap`

> Lập ngày 2026-11-17, trên `main` @ `a3afd2f` cộng với các thay đổi chưa commit ở `cli.py` và `.env.example`.
> Số dòng ghi trong file này đúng tại thời điểm lập; khi bạn bắt đầu sửa, số dòng sẽ lệch, nên **tìm theo tên hàm**.
> Cách làm việc (bạn tự code, Claude làm tutor) xem ở [`CLAUDE.md`](../CLAUDE.md).

## Bảng tiến độ

| PR | Nhánh | Nội dung | Ước lượng (gồm thời gian học) | Trạng thái |
|---|---|---|---|---|
| 0 | `chore/add-claude-md` | Chuẩn bị | 0.5h | ☑ |
| 1 | `fix/transcript-integrity` | #1, #1b, #7 | 4–6h | ☑ |
| 2 | `fix/bash-process-tree` | #2 | 6–10h | ☐ |
| 3 | `fix/bash-blocklist` | #4 + lớp xin phép (Q1) | 5–8h | ◐ |
| 4 | `fix/read-edit-edges` | #3, #5, E, F | 4–6h | ☐ |
| 5 | `fix/provider-robustness` | #9, #10, #11 | 6–8h | ☐ |
| 6 | `fix/session-cli` | #6, #8 | 3–4h | ☐ |
| 7 | `chore/prompt-env-and-cleanup` | D, H | 2–3h | ☐ |
| | | **Cộng** | **khoảng 28–40h**, cộng review thành **khoảng 35–50h** | |

Ký hiệu trạng thái: ☐ chưa làm · ◐ đang làm · ☑ đã merge

**Thứ tự:** hiện xếp theo **mức nghiêm trọng**. Có một phương án khác là xếp theo **độ khó tăng dần**: 0 → 1 → 4 → 6 → 5 → 2 → 3 → 7. Phương án này giúp có đà ngay từ đầu; đổi lại, lỗi treo của `bash` sẽ được sửa muộn hơn. Bạn chưa chọn thì giữ thứ tự hiện tại.

**Mức độ chắc chắn:** mọi lỗi dưới đây đều **đã chạy thử để xác nhận**, chỉ trừ F (ghi file không nguyên tử), D và H. Ba mục này là nhận định rút ra từ việc đọc code.

---

## Quyết định đang chờ

| # | Câu hỏi | Mặc định nếu chưa quyết | Cần chốt trước |
|---|---|---|---|
| Q1 | ~~Lớp xin phép người dùng (human-in-the-loop) làm ngay đợt này, hay để sang giai đoạn nâng cấp?~~ **Đã chốt 2026-12-10:** làm luôn trong PR 3, theo kiểu allowlist (xem PR 3, phần B) | — | PR 3 |
| Q2 | Throttle mặc định: giữ 10 RPM (an toàn với gói free) hay 0 (nhanh, dựa vào retry khi gặp 429)? | Giữ 10 và cho phép cấu hình | PR 5 |
| Q3 | `/clear` sẽ tạo session mới như `/new`, hay chỉ ghi một dấu mốc vào file cũ? | Tạo session mới | PR 6 |
| Q4 | `.tap-sessions` giữ trong repo hay chuyển ra `~/.tap/sessions/`? | Giữ nguyên, xem lại khi nâng cấp | sau đợt này |

---

## PR 1 — Tính toàn vẹn của transcript

**Bất biến được giữ:** mỗi message assistant có k tool call phải được theo sau **ngay** bởi đúng k kết quả, cùng thứ tự. Nếu thiếu, request kế tiếp bị Gemini từ chối (`INVALID_ARGUMENT`), và vì model không có trí nhớ nên mọi request sau đều gửi lại transcript lỗi, làm session kẹt vĩnh viễn.

**Đã sửa:**

| Lỗi | Trước | Sau | Commit |
|---|---|---|---|
| #1 tầng Agent | `cancel_pending_tool_calls` gom ID đã trả lời trên **toàn bộ** transcript. ID bị dùng lại thì lời gọi mới bị coi là đã trả lời, nên Ctrl+C để lại lời gọi mồ côi | Chỉ xét block assistant **cuối** có tool_calls và ghép kết quả **theo vị trí**. Block hở ở giữa transcript được giữ nguyên, không vá | `83a0376` |
| #1b oracle | Fixture `assert_no_orphaned_tool_calls` dùng đúng logic so ID như code, nên không bắt được lỗi | Fixture kiểm theo vị trí và thứ tự, có test riêng cho chính nó (`tests/test_transcript_oracle.py`) | `83a0376` |
| #1 tầng Provider | ID = `call_{i}_{tên tool}`, lặp lại giữa các response | Dùng `fc.id` Gemini gửi, thiếu thì sinh `uuid4`; gửi lại ID trong `FunctionCall` và `FunctionResponse`. Đã thử với API thật: Gemini trả ID dạng `call_<số>` và chấp nhận khi gửi lại | `bfb8876` |
| #7 `/resume` | File bị kill giữa lúc tool chạy (`finally` không chạy) được load nguyên trạng, request đầu tiên lỗi | `_cmd_resume` vá ngay **sau** `set_on_message` để kết quả được ghi vào đúng file đang resume; in số lời gọi đã vá. Đã thử tay: đóng terminal khi tool đang chạy → `/resume` → chat tiếp bình thường | `8c8df04` |

Test: 162 → 199 (tất cả pass). `/resume` có 3 test mới trong `tests/test_cli.py`.

**Học được (ngắn):**
- ID trùng tự nó không gây hại; lỗi là do code **giả định** ID duy nhất. Khi định danh không đáng tin thì dựa vào vị trí.
- Vấn đề oracle: công cụ kiểm phải độc lập với giả thiết của code được kiểm. Test phải **fail đúng assert, vì đúng lỗi** trước khi sửa.
- `KeyboardInterrupt` ⊂ `BaseException`, đi xuyên `except Exception`. `finally` chạy khi Python tự dọn stack (return, exception, Ctrl+C, `close()`), không chạy khi tiến trình bị hệ điều hành giết.
- Thứ tự hai dòng có thể quyết định tính đúng: vá trước `set_on_message` thì kết quả rơi vào file session cũ. Chứng minh bằng bất biến "RAM = file đang resume".

**Còn lại (tuỳ chọn):**
- [ ] Thêm `tool_call_id` vào `ToolCallStartEvent` (khoảng 20 phút). Lớp xin phép và việc chạy tool song song sau này sẽ cần trường này.
- [ ] Test cho dòng `[Repaired N …]` mà `/resume` in ra (dùng `capsys`).

---

## PR 2 — Timeout của `bash` không kill được tiến trình con

### #2

- **Bất biến bị vi phạm:** *một lệnh có timeout T phải kết thúc trong khoảng T giây.*
- **Nơi xảy ra:** [`tools/bash.py:92-110`](../src/tap/tools/bash.py#L92-L110), chỗ gọi `subprocess.run(..., shell=True, timeout=...)`.
- **Bằng chứng:** `test_bash_timeout` đặt `timeout=1` nhưng chạy mất **5.11s**. Với lệnh `python -m http.server` hay `npm run dev`, agent sẽ treo vĩnh viễn.
- **Cơ chế:**
  1. `shell=True` sinh ra cây tiến trình `python (tap) → cmd.exe → lệnh thật`.
  2. Khi hết giờ, `subprocess.run` chỉ kill **`cmd.exe`**.
  3. Lệnh thật vẫn sống và vẫn giữ đầu ghi của **pipe** stdout/stderr.
  4. `communicate()` đọc tới khi pipe đóng (EOF), mà pipe chỉ đóng khi lệnh thật chết, nên `communicate()` treo.
- **Khái niệm cần học** (phần này lạ nhất với nền toán, nên dành thời gian):
  - Process và PID; quan hệ cha–con; cây tiến trình.
  - Pipe và EOF: vì sao người đọc phải chờ *mọi* người ghi đóng pipe thì mới thấy EOF.
  - Process group và session (POSIX), signal `SIGTERM`/`SIGKILL`.
  - Trên Windows: không có signal kiểu POSIX; dùng `CREATE_NEW_PROCESS_GROUP` và `taskkill /F /T`.
- **Gợi ý hướng:** bỏ `subprocess.run`, tự quản lý `subprocess.Popen` rồi gọi `proc.communicate(timeout=...)`. Khi gặp `TimeoutExpired`, kill **cả cây** rồi gọi `communicate()` thêm một lần để dọn pipe. Nên tách riêng một hàm `_kill_tree(proc)` cho mỗi nền tảng.
- **Test:**
  - Sửa `test_bash_timeout` để assert thời gian chạy dưới 3s, đo bằng `time.monotonic()`.
  - Thêm test lệnh sinh tiến trình con ngủ lâu.
  - Thử tay với `python -m http.server`.
- [ ] Đọc và tự thử các khái niệm trên, ví dụ quan sát cây tiến trình bằng Task Manager hoặc `tasklist`
- [ ] Test thời gian chạy (phải fail trước khi sửa)
- [ ] Cài đặt cho Windows
- [ ] Cài đặt cho POSIX (khó test trên máy Windows; có thể nhờ CI hoặc WSL)
- [ ] Thử tay với một lệnh server
- **Ghi chú đã học được:**

---

## PR 3 — Blocklist của `bash` và lớp xin phép người dùng

> **Đọc phần này trước nếu đang mở chat mới.** PR 3 được làm **trước PR 2**. Hai PR sửa hai vùng tách nhau trong `bash.py`: PR 3 sửa `_DANGEROUS_PATTERNS`/`_is_dangerous`, còn PR 2 sửa khối `subprocess.run` trong `_run`. Vì vậy không có xung đột, và thứ tự trong bảng giữ nguyên.
> **Mục tiêu:** merge xong trong **thứ 5–6 (2026-12-10 → 11)**, để cuối tuần không còn việc dở trên máy công ty.

### Kế hoạch 2 ngày

| Ngày | Phần | Commit dự kiến |
|---|---|---|
| T5 2026-12-10 | **A.** Blocklist: khái niệm → test bảng (fail) → regex → sửa README | `fix(bash): match blocklist by command position, not substring (#4)` |
| T6 2026-12-11 | **B.** Lớp xin phép: chốt các câu B1–B4 → test (fail) → wrapper cho `tool_executor` → thử tay → mở PR | `feat(cli): ask before running bash commands outside an allowlist` |

**Phương án dự phòng:** nếu chiều thứ 6 phần B chưa xong, mở PR chỉ gồm phần A và merge, còn phần B thì push lên một nhánh riêng (`feat/permission-layer`). Như vậy máy khác pull về là làm tiếp được, không phải xử lý conflict.

Mỗi phần đi theo vòng lặp trong [`CLAUDE.md`](../CLAUDE.md): khái niệm → vì sao hỏng → gợi ý → **test fail trước** → sửa → review diff.

### #4 — Vừa chặn nhầm vừa dễ lách, và README nói quá

- **Bất biến bị vi phạm:** README khẳng định *"filesystem access is confined to the project directory"*. Điều này sai: `bash` không bị giới hạn gì ngoài thư mục làm việc (cwd).
- **Nơi xảy ra:** [`tools/bash.py:23-51`](../src/tap/tools/bash.py#L23-L51) và README (mục Features, Design notes).
- **Bằng chứng:**
  - Bị chặn nhầm: `grep -rn "shutdown" src`.
  - Lọt qua: `rm -f -r`, `find . -delete`, `git clean -fdx`, `git reset --hard`, `shutil.rmtree`, `Remove-Item -Recurse`.
- **Khái niệm:**
  - So khớp chuỗi con khác với regex có ranh giới từ (`\b`).
  - **Mô hình mối đe doạ (threat model):** blocklist không bao giờ đầy đủ, vì có vô số cách viết khác nhau cho cùng một hành động. An toàn thật đến từ allowlist cộng với việc hỏi người dùng (Q1).
- **Gợi ý:** dùng regex với `\b`; bổ sung các mẫu còn thiếu; sửa README cho trung thực.
- **⚠ Bổ sung 2026-12-10, gợi ý `\b` ở trên chưa đủ:** `\bshutdown\b` **vẫn khớp** `grep -rn "shutdown" src`, vì "shutdown" ở đó là một từ trọn vẹn. `\b` chỉ sửa được loại chặn nhầm "chuỗi con nằm giữa từ" (vd `reformat ` khớp `format `). Câu hỏi cần trả lời trước khi viết regex: *tên lệnh nguy hiểm nằm ở **vị trí** nào trong một dòng shell?* Gợi ý: đầu dòng, hoặc ngay sau `;`, `&&`, `||`, `|`.
- **Nơi README nói quá** (đã kiểm trên `main` @ `076609e`): dòng 20 (*"filesystem access is confined to the project directory"*) và dòng 41 (*"`write`/`edit`/`bash` are locked to the project directory"*). `bash` chỉ **bắt đầu** ở thư mục project; nó vẫn `cd ..` được, hoặc ghi vào đường dẫn tuyệt đối. Mô tả tool trong `bash.py` (`description`, câu "Dangerous commands … are blocked") cũng nên xem lại.
- [x] Test dạng bảng với `pytest.mark.parametrize`, gồm cả lệnh phải chặn và lệnh phải cho qua. Các phản ví dụ phải có trong bảng: `grep -rn "shutdown" src` (cho qua); `rm -f -r x`, `find . -delete`, `git clean -fdx`, `git reset --hard`, `Remove-Item -Recurse` (chặn); một lệnh nguy hiểm đứng sau `&&` (chặn)
- [x] Xác nhận test **fail đúng lý do** trên code cũ (17 `AssertionError`, không có lỗi import/kiểu)
- [x] Chuyển sang regex (`START`, `SEG`, đệ quy cho `bash -c`/`cmd /c`); 2 giới hạn ghi bằng `xfail(strict=True)`
- [x] Test bất biến: không mẫu nào khớp chuỗi rỗng
- [x] Sửa README (dòng 20, 41), `description` và docstring `bash.py`; CHANGELOG mục Fixed/Internal. Test: 236 → 284
- **Ghi chú đã học được:**

### B — Lớp xin phép người dùng (Q1, chốt 2026-12-10)

- **Thiết kế đã chốt: kiểu C, tức allowlist kết hợp blocklist.**
  - Lệnh khớp blocklist → **chặn hẳn**, không hỏi (giữ hành vi của phần A).
  - Lệnh khớp allowlist (chỉ đọc: `ls`, `dir`, `git status`, `git diff`, `pytest`, …) → chạy luôn.
  - Còn lại → **hỏi người dùng** trước khi chạy.
- **Vì sao không chỉ hỏi lệnh nguy hiểm (kiểu B):** gọi D là tập lệnh nguy hiểm, S là tập lệnh an toàn; cả hai đều không liệt kê đầy đủ được.
  - Blocklist xấp xỉ D từ bên trong. Phần thiếu lọt qua **mà không hỏi**, nên lỗi rơi về phía nguy hiểm.
  - Allowlist xấp xỉ S từ bên trong. Phần thiếu bị **hỏi thừa**, nên lỗi rơi về phía an toàn.
  - Hỏi mọi lệnh (kiểu A) thì người dùng sẽ bấm "y" theo phản xạ, và việc hỏi mất tác dụng.
- **Phản ví dụ phải xử lý:** `ls && rm -rf x` bắt đầu bằng `ls`. Nếu chỉ xét từ đầu tiên thì lệnh này lọt allowlist. Allowlist phải xét **mọi đoạn** của lệnh, hoặc coi mọi lệnh có toán tử nối (`&&`, `|`, `;`, `>`…) là "phải hỏi".
- **Chỗ gắn vào code:** `AgentHarness` nhận `tool_executor` (`src/tap/harness.py`, docstring dòng 9–11 đã dự tính cho việc này); `cli.py` đang truyền `registry.execute` (dòng 216 trên `main` @ `076609e`). Bọc hàm này lại, **không sửa Agent**.
- **Câu hỏi cần chốt đầu ngày thứ 6:**
  - **B1.** Chế độ one-shot (`tap "..."`, hàm `run_one_shot`) không có người trả lời. Khi đó từ chối, cho chạy, hay thêm cờ `--yes`?
  - **B2.** Người dùng từ chối thì trả `ToolResult` gì, để model hiểu và không thử lại y hệt?
  - **B3.** Ctrl+C đúng lúc đang hỏi: `input()` ném `KeyboardInterrupt`, nhưng `_safe_execute` chỉ bắt `Exception`, nên exception này đi lên `finally` của Harness và chạy `cancel_pending_tool_calls`. Cần test lại bất biến của PR 1 ("k lời gọi → k kết quả") cho ca này.
  - **B4.** Áp dụng cho cả `write`/`edit`, hay chỉ `bash`? Mặc định: chỉ `bash` cho vừa 2 ngày; `write`/`edit` chuyển sang danh sách nâng cấp.
- [ ] Chốt B1–B4 (ghi kết quả vào đây)
- [ ] Test: monkeypatch `input()`; mỗi nhánh y / n / Ctrl+C có test riêng; thêm test cho phản ví dụ `ls && …`
- [ ] Xác nhận test fail đúng lý do
- [ ] Cài wrapper và nối vào `cli.py`
- [ ] Thử tay với Gemini thật: một lệnh được allowlist, một lệnh phải hỏi (trả lời y rồi n), Ctrl+C lúc đang hỏi rồi gõ tiếp
- [ ] Sửa README: mục Features và Design notes, mô tả đúng cơ chế mới
- **Ghi chú đã học được:**

---

## PR 4 — Các ca biên của `read` và `edit`

### #3 — Thông báo OVERSIZE sai đơn vị và thiếu offset tiếp theo
- **Nơi xảy ra:** [`tools/read.py:159`](../src/tap/tools/read.py#L159).
- **Bằng chứng:** in ra `has 2 chars`, nhưng 2 là số **dòng** (`file_len`). Thông báo cũng không có `offset=` nên model không biết đọc tiếp từ đâu.
- **Gợi ý:** làm theo định dạng của nhánh `MORE`; nếu dòng bị cắt là dòng cuối thì bỏ phần offset.
- [ ] Test → sửa
- **Ghi chú đã học được:**

### #5 — `apply_edits` bỏ sót các lần khớp chồng lên nhau
- **Bất biến:** *`old` khớp tại đúng một vị trí.*
- **Nơi xảy ra:** [`tools/edit.py:315`](../src/tap/tools/edit.py#L315); `str.count` chỉ đếm các lần khớp **không chồng nhau**.
- **Bằng chứng:** `"aa"` trong `"aaa"` có hai vị trí (0 và 1), nhưng `count` trả về 1, nên edit được áp dụng thay vì báo mơ hồ.
- **Gợi ý:** gọi `find` lần thứ hai, bắt đầu từ `first + 1`.
- [ ] Test → sửa
- **Ghi chú đã học được:**

### E — Mô tả tool `edit` lệch với schema
- **Nơi xảy ra:** [`tools/edit.py:155`](../src/tap/tools/edit.py#L155) nói `old_text`, trong khi schema là `edits[].old`/`edits[].new`, và class `Edit` không có `Field(description=...)`.
- **Khái niệm:** model chỉ "nhìn thấy" mô tả và JSON schema; nếu hai thứ này mâu thuẫn, model sẽ đoán sai tên trường.
- [ ] Sửa mô tả và thêm description cho từng trường
- [ ] Test: in `EditTool().input_schema` và kiểm có description

### F — Ghi file không nguyên tử
- **Bất biến:** *sau một lần ghi, file hoặc là bản cũ nguyên vẹn, hoặc là bản mới nguyên vẹn, không có trạng thái ở giữa.*
- **Nơi xảy ra:** `tools/write.py:53` và [`tools/edit.py:417`](../src/tap/tools/edit.py#L417). Mở file ở chế độ `"w"` sẽ xoá nội dung **ngay lập tức**, rồi mới ghi.
- **Khái niệm:** ghi nguyên tử bằng cách ghi ra file tạm rồi `os.replace`. Phải đặt file tạm **cùng thư mục** với file đích, vì đổi tên giữa hai ổ đĩa không còn nguyên tử. Trên Windows, `os.replace` lỗi nếu file đang bị chương trình khác mở.
- **Gợi ý:** viết helper dùng chung, ví dụ `tools/_fs.py: atomic_write(path, text)`, rồi gọi nó từ `write` và `edit`.
- [ ] Viết helper và test cho helper
- [ ] Dùng helper trong `write` và `edit`
- **Ghi chú đã học được:**

---

## PR 5 — Độ bền của provider

### #9 — Thông báo lỗi lọt vào transcript như lời của model
- **Bất biến:** *transcript chỉ chứa những gì model thực sự nói và những gì tool thực sự trả về.*
- **Nơi xảy ra:** [`agent.py:177-191`](../src/tap/agent.py#L177-L191) thêm message vào transcript **trước** khi kiểm `stop_reason == "error"`. [`providers/gemini.py:219-226`](../src/tap/providers/gemini.py#L219-L226) bỏ mất nội dung đã sinh khi gặp `MAX_TOKENS`.
- **Bằng chứng:**
  - Provider trả lỗi thì transcript thành `[User, Assistant(stop_reason=error)]`. Lượt sau, dòng `[Gemini blocked…]` được gửi lên với role `model`.
  - Provider ném exception hai lần thì transcript thành `[User, User]`: hai message user liền nhau, không có câu trả lời.
- **Đã kiểm trong SDK 2.17.0:** `FinishReason` có `MALFORMED_FUNCTION_CALL`, `UNEXPECTED_TOOL_CALL`, `TOO_MANY_TOOL_CALLS`, nhưng code chưa có thông báo riêng cho chúng.
- **Gợi ý:**
  1. Message lỗi chỉ phát ra thành event, không thêm vào transcript.
  2. Khi provider ném exception: cân nhắc gỡ `UserMessage` vừa thêm, hoặc ghi rõ cách xử lý trong docstring. Mỗi cách có được và mất gì?
  3. Thêm mô tả cho các finish reason mới.
  4. `MAX_TOKENS`: giữ phần text đã sinh để hiển thị, nhưng vẫn báo lỗi.
- **Lưu ý:** việc này đổi hành vi đang có test (`test_agent_provider_exception_yields_error_event`, các test trong `test_gemini_parse.py`), nên test cũ phải sửa theo, và sửa có chủ đích.
- [ ] Test cho từng điểm → sửa
- **Ghi chú đã học được:**
  - Retry là chuyện nội bộ của Provider: `generate` chỉ **đọc** `messages`, Agent chỉ **ghi** (append `Assistant`) **sau khi** `generate` trả về. Retry hết lượt → `GeminiProviderError` → Agent bắt ở `except Exception`, `return` trước dòng append → transcript bị bỏ lại `[…, User]`; người dùng gõ tiếp và lại lỗi → `[User, User]`. Đó là gốc của bằng chứng thứ hai ở trên.

### #10 — Throttle cứng 10 RPM
- **Nơi xảy ra:** [`providers/gemini.py:52`](../src/tap/providers/gemini.py#L52); `cli.py` không truyền tham số này, và `Settings` không có.
- **Hậu quả:** mỗi lần gọi model cách nhau ít nhất 6s, nên một lượt 10 vòng mất khoảng 54s chỉ để chờ.
- **Khái niệm:** rate limiting phía client khác với retry khi server trả 429; mỗi cách có được và mất gì.
- **Gợi ý:** thêm `TAP_REQUESTS_PER_MINUTE` vào `Settings`, cập nhật `.env.example`, README và `/config` (mặc định theo Q2).
- [ ] Thêm setting, nối vào provider, kèm test (đã có `test_build_wires_thinking_budget` làm mẫu)
- **Ghi chú đã học được:**
  - Số liệu thật (session `20261120-085303`): 4 lần gọi model mất 37s, trong đó ≥24s là throttle; người dùng sốt ruột bấm Ctrl+C ở lần gọi thứ 5.
  - 2026-11-19 gặp 429 liên tục: 429 nằm trong `_RETRYABLE_CODES` nên retry 5 lần (≈31s backoff) rồi mới báo lỗi — vô ích nếu là quota theo ngày. Quota tính **theo project**, không theo key (key mới trong project cũ vẫn bị). Chưa đọc được nguyên văn thông báo 429 nên chưa xác định là quota phút hay ngày.

### #11 — Retry không bắt lỗi mạng
- **Nơi xảy ra:** [`providers/gemini.py:104`](../src/tap/providers/gemini.py#L104) chỉ bắt `errors.APIError` và `TimeoutError`.
- **Đã kiểm:** `httpx.ReadTimeout` **không** phải lớp con của `TimeoutError`. Chuỗi kế thừa là `ConnectError → NetworkError → TransportError → RequestError → HTTPError`.
- **Khái niệm:** cây kế thừa exception; bắt lớp cha thì bắt được cả nhóm con. Bắt rộng quá cũng nguy hiểm.
- **Gợi ý:** bắt thêm `httpx.TransportError`; khai báo `httpx` trong `pyproject.toml` vì code import trực tiếp.
- [ ] Test: monkeypatch để client ném `httpx.ConnectError` hai lần rồi thành công; dùng lại cách giả `sleep` trong `test_provider_retry.py`
- **Ghi chú đã học được:**
  - Retry lọc **hai tầng**: `except (APIError, TimeoutError)` lọc theo **class**, `exc.code in _RETRYABLE_CODES` lọc theo **giá trị**. "Là `ServerError`" không suy ra "được retry" (phản ví dụ 501); "được retry" không suy ra "lỗi server" (429 là `ClientError`).
  - Vòng retry với `max_retries = m`: `range(1, m + 2)` có m + 1 vòng, m lần ngủ (lỗi **hàng rào**: n lần gọi → n − 1 khoảng chờ; `range(a, b)` có b − a phần tử). m = 5: 6 vòng, ngủ 2^5 − 1 = 31s.
  - Mỗi vòng thoát qua 4 cửa: `return` (102), `continue` (116), `raise` (119), exception không bị bắt. Chỉ `continue` sang vòng sau, và vòng cuối (`attempt = m + 1`) bị khoá cửa này → dòng 123 không chạy tới. **Giả thiết ngầm:** vòng `for` chạy ít nhất một lần. Phản ví dụ: m ≤ −1 → `range` rỗng → không gọi API lần nào mà vẫn báo "Max retries exceeded". Hiện không xảy ra vì `cli.py` không truyền `max_retries`; nếu sau này cho cấu hình thì cần lính gác như `ge=1` của `tap_max_iterations` (`config.py`).

---

## PR 6 — Session và CLI

### #6 — `/clear` không tạo file session mới, plan không được reset
- **Bất biến:** *nội dung `/resume` nạp lại phải đúng bằng transcript lúc thoát.*
- **Nơi xảy ra:** [`cli.py:426-429`](../src/tap/cli.py#L426-L429); `/new` và `/resume` cũng không đụng tới `plan_state`.
- **Bằng chứng:** chat "BEFORE CLEAR", rồi `/clear`, rồi chat "after clear". Khi resume, cả hai message đều quay lại.
- **Gợi ý:** theo Q3; thêm `PlanState.clear()` và gọi nó ở `/clear`, `/new` và `/resume`.
- [ ] Test → sửa
- **Ghi chú đã học được:**

### #8 — Session ID trùng trong cùng một giây, và không kiểm ID
- **Nơi xảy ra:** [`storage.py:429-446`](../src/tap/storage.py#L429-L446).
- **Bằng chứng:**
  - Gọi `new_session()` hai lần liên tiếp cho ra cùng ID và cùng file. Chạy `tap "..."` hai lần trong một script là dính.
  - `store.load("../evil")` đọc được file nằm **ngoài** thư mục session (path traversal).
- **Khái niệm:** va chạm ID (bài toán ngày sinh — tính thử với hậu tố 4 ký tự hex thì xác suất trùng là bao nhiêu); mode `"x"` khi mở file (tạo mới, báo lỗi nếu đã tồn tại); kiểm đầu vào bằng regex.
- **Gợi ý:** ID dạng `YYYYMMDD-HHMMSS-<hex ngẫu nhiên>`, vẫn sắp xếp đúng theo thời gian; tạo file bằng `open(path, "x")`; kiểm ID bằng regex trong `load` và `open_existing`; bỏ `sleep(1.1)` trong [`tests/test_storage.py:86`](../tests/test_storage.py#L86).
- [ ] Test → sửa
- **Ghi chú đã học được:**

---

## PR 7 — Prompt và dọn dẹp

### D — Prompt không có thông tin môi trường
- **Vấn đề:** model không biết OS, shell hay ngày hiện tại. Tool tên là `bash` nhưng trên Windows lại chạy `cmd.exe`.
- **Gợi ý:** thêm một khối `<environment>` gồm OS (`platform.system()`), shell thực tế, thư mục làm việc và ngày. Lưu ý `test_prompt.py` có thể đang so khớp chuỗi.
- **Bằng chứng thật:** session `20261120-085303`, model gọi `ls -la` → lỗi trên `cmd.exe` → tốn thêm 1 vòng gọi model mới chuyển sang `dir`. Session `20261119-135737`, model đoán `read("readme")` → không tìm thấy (không biết trong thư mục có file gì).
- [ ] Test → sửa

### H — Việc vặt
- [ ] Chuyển `pytest` từ `dependencies` sang nhóm `dev` trong `pyproject.toml`
- [ ] Khai báo `python-dotenv` và `httpx`, vì code import trực tiếp
- [ ] Dọn chuỗi tiếng Việt còn sót: `tools/plan.py:62`, `tools/_paths.py:47`, và comment trong một số file test
- [ ] README: sửa số test (158 → số thực tế); argparse: bỏ chữ "(v4)"
- [ ] CHANGELOG: thêm mục `[0.4.1]` liệt kê các bản sửa

---

## Điều kiện để chuyển sang nâng cấp

- [ ] Toàn bộ test pass; test suite chạy dưới 10s; `test_bash_timeout` dưới 3s
- [ ] Chạy tay một kịch bản thật: đọc file → sửa → chạy test → Ctrl+C giữa chừng → gõ tiếp → `/resume`
- [x] Chốt Q1 (2026-12-10: làm trong PR 3)
- [ ] Chốt Q4

## Danh sách nâng cấp (sau đợt này, chưa ước lượng)

- Lớp xin phép cho `write` và `edit` (phần `bash` làm trong PR 3, tuỳ theo B4)
- Quản lý context: đếm token, cắt kết quả tool cũ, compaction
- Streaming: đổi Protocol của provider để trả về delta
- Lưu plan vào session
- Provider thứ hai (OpenAI hoặc Anthropic)

---

## Nhật ký

| Ngày | Máy | Việc đã làm | Học được |
|---|---|---|---|
| 2026-11-17 | công ty | Lập kế hoạch; xác nhận lại lỗi #1–#11 bằng chạy thử; phát hiện #1b | — |
| 2026-11-17 | công ty | PR 0: baseline, tách 2 commit (code / tài liệu), đặt danh tính git local, cấu hình push bằng token cá nhân | Author (`user.name`/`email`) khác danh tính đăng nhập (credential); repo public chỉ cho đọc, ghi cần quyền collaborator; CRLF/LF với `autocrlf` |
| 2026-11-18→20 | công ty | Học nền cho PR 1 qua câu hỏi kiểm tra: transcript, sinh ID, lần theo Ctrl+C, cây exception, Harness/Agent; phân tích session thật; gặp 429 ngày 19 | Tóm tắt ở mục PR 1; ghi chú #10, D |
| 2026-11-23 | công ty | Bài 0 (câu 503): lần theo vòng retry của `generate`, vai trò người phiên dịch, model không có trí nhớ, `max_iterations` và `max_retries` | Lỗi hàng rào (dính 2 lần); ca tập rỗng làm "never reached" sai; lọc exception theo class và theo giá trị; kết luận đúng nhưng lý do phải chịu được phản ví dụ. Ghi chú ở #9, #11 |
| 2026-12-09→10 | công ty | PR 1: sửa #1 (Agent + Provider), #1b (oracle), #7 (`/resume`); thử tay với Gemini thật; 3 commit `83a0376`, `bfb8876`, `8c8df04` | Vấn đề oracle; test phải fail đúng lý do; `finally` không chạy khi bị kill; thứ tự vá sau `set_on_message` (chứng minh bằng bất biến RAM = file) |
