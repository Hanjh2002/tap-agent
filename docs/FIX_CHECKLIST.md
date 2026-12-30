# Kế hoạch sửa lỗi trước khi nâng cấp `tap`

> Lập ngày 2026-11-17, trên `main` @ `a3afd2f` cộng với các thay đổi chưa commit ở `cli.py` và `.env.example`.
> Số dòng ghi trong file này đúng tại thời điểm lập; khi bạn bắt đầu sửa, số dòng sẽ lệch, nên **tìm theo tên hàm**.
> Cách làm việc (bạn tự code, Claude làm tutor) xem ở [`CLAUDE.md`](../CLAUDE.md).

## Bảng tiến độ

| PR | Nhánh | Nội dung | Ước lượng (gồm thời gian học) | Trạng thái |
|---|---|---|---|---|
| 0 | `chore/add-claude-md` | Chuẩn bị | 0.5h | ☑ |
| 1 | `fix/transcript-integrity` | #1, #1b, #7 | 4–6h | ☑ |
| 2 | `fix/bash-process-tree` | #2 (làm ở máy nhà) | 6–10h | ☐ |
| 3 | `fix/bash-blocklist` | #4 + lớp xin phép (Q1) | 5–8h | ☑ |
| 4 | `fix/read-edit-edges` (PR #9) + `fix/read-oversize-edges` (PR #10) | #3, #5, E, F · G, I, J, K, L | 4–6h + khoảng 4–5h | ☑ |
| 5 | `fix/provider-robustness` | #9, #10, #11 | 6–8h (nên tính 10–14h, xem PR 5) | ◐ #9, #10, #11 xong; chưa push |
| 6 | `fix/session-cli` (PR #12) | #6, #8 | 3–4h | ☑ |
| 7 | `chore/prompt-env-and-cleanup` | D, H, N | 2–3h | ☐ |
| | | **Cộng** | **khoảng 28–40h**, cộng review thành **khoảng 35–50h** | |

Ký hiệu trạng thái: ☐ chưa làm · ◐ đang làm · ☑ đã merge

**Thứ tự:** hiện xếp theo **mức nghiêm trọng**. Có một phương án khác là xếp theo **độ khó tăng dần**: 0 → 1 → 4 → 6 → 5 → 2 → 3 → 7. Phương án này giúp có đà ngay từ đầu; đổi lại, lỗi treo của `bash` sẽ được sửa muộn hơn. Bạn chưa chọn thì giữ thứ tự hiện tại.

**Mức độ chắc chắn:** mọi lỗi dưới đây đều **đã chạy thử để xác nhận**, chỉ trừ F (ghi file không nguyên tử), D và H. Ba mục này là nhận định rút ra từ việc đọc code.

---

## Quyết định đang chờ

| # | Câu hỏi | Mặc định nếu chưa quyết | Cần chốt trước |
|---|---|---|---|
| Q1 | ~~Lớp xin phép người dùng (human-in-the-loop) làm ngay đợt này, hay để sang giai đoạn nâng cấp?~~ **Đã chốt 2026-12-10:** làm luôn trong PR 3, theo kiểu allowlist (xem PR 3, phần B) | — | PR 3 |
| Q2 | ~~Throttle mặc định: giữ 10 RPM (an toàn với gói free) hay 0 (nhanh, dựa vào retry khi gặp 429)?~~ **Đã chốt 2026-12-29:** giữ 10, cấu hình qua `TAP_REQUESTS_PER_MINUTE`; `0` = không giới hạn (xem PR 5, #10) | — | PR 5 |
| Q3 | ~~`/clear` sẽ tạo session mới như `/new`, hay chỉ ghi một dấu mốc vào file cũ?~~ **Đã chốt (PR 6):** cách A, `/clear` là `/new` (file mới, giữ file cũ, xoá plan) | — | PR 6 |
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

> Làm ở máy nhà.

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

**Bất biến được giữ:**
- Không lệnh bash nào chạy mà người dùng **không biết**: mỗi lệnh rơi vào đúng một trong ba lớp *block* / *allow* / *ask*, và mọi thứ không chắc chắn đều rơi về *ask*.
- Thứ người dùng nhìn thấy **chính là** lệnh sẽ chạy.

**Đã làm:**

| Phần | Trước | Sau |
|---|---|---|
| A. Blocklist (#4) | So khớp chuỗi con: chặn nhầm `grep -rn "shutdown" src`, để lọt `rm -f -r`, `git clean -fdx`, `git reset --hard`, `find . -delete`, `Remove-Item -Recurse` | Regex chỉ khớp ở **vị trí lệnh** (đầu dòng hoặc sau `;` `&` `&&` `\|` `\|\|`); `bash -c`/`cmd /c` được bóc ra và kiểm đệ quy. README không còn nói `bash` bị giới hạn trong project. Commit `3c50237` |
| B. Lớp xin phép | Model chạy mọi lệnh không bị blocklist chặn, không hỏi ai | `tap.permissions`: block → allow → ask. Allowlist gồm `ls`, `dir`, `pwd`, `git status/diff/log/show`, sau 4 điều kiện loại trừ (ký tự không in được, toán tử shell, lệnh rỗng, `--output`). Bọc `tool_executor` nên Agent và Harness không đổi |
| B. REPL | — | In đủ lệnh rồi hỏi `[y/N]`; Enter/EOF = không; Ctrl+C = huỷ cả lượt, transcript vẫn hợp lệ. Lệnh có ký tự điều khiển hiện bằng `repr` kèm cảnh báo |
| B. One-shot | — | Từ chối mọi lệnh loại *ask*, **không đọc stdin** (`echo y \| tap "..."` không duyệt được), báo ra stderr kèm cách chạy bằng REPL |
| B. Nối vào CLI | `tool_executor=registry.execute` | `build_agent_and_harness(*, ask)` bắt buộc truyền; `_pick_ask` chọn chính sách bằng đúng điều kiện `main` dùng để chọn chế độ |
| Lỗ `git.bat` (Windows) | cmd.exe tìm chương trình trong cwd trước `PATH`: `write("git.bat")` rồi `git status` (được allow) chạy file giả | Process con nhận bản sao env cộng `NoDefaultCurrentDirectoryInExePath=1` |
| B. Câu trả lời của `ask` | — | `ask` trả về `Decision` (`APPROVED` / `DECLINED` / `UNAVAILABLE`) thay vì `bool`. Lệnh chỉ chạy khi `decision is Decision.APPROVED`; mọi giá trị khác, kể cả giá trị lạ, đều không chạy |
| Thông báo cho model | Model không biết có bước xin phép; câu từ chối gộp hai lý do ("declined, or could not be asked"), nên model đoán sai lý do rồi tự đi đọc code để điều tra | Mô tả tool `bash` nói rõ lệnh cần người dùng duyệt trong terminal, và model không thấy câu hỏi. Câu từ chối: `ok=False`, nêu lệnh, đúng **một** lý do (`USER_DECLINED_NOTE` hoặc `CANNOT_ASK_NOTE`), "không chạy lại, không đổi biến thể" |

Test: 236 → 284 (phần A) → **394** (phần B; 3 xfail có chủ đích). Toàn bộ chạy không cần API key.

**Học được (ngắn):**
- Blocklist xấp xỉ tập nguy hiểm từ bên trong, nên phần thiếu **lọt qua im lặng**; allowlist xấp xỉ tập an toàn từ bên trong, nên phần thiếu chỉ **hỏi thừa**. Chọn sai số rơi về phía an toàn.
- `\b` không sửa được chặn nhầm khi từ khoá là một từ trọn vẹn; câu hỏi đúng là "tên lệnh nằm ở **vị trí** nào".
- Hiển thị phải là đơn ánh: in thẳng `\r` thì hai lệnh khác nhau trông như nhau.
- Allowlist kiểm **tên**, nhưng thứ chạy là **file**; tên được phân giải theo cwd mà model ghi được.
- `env=` **thay** toàn bộ môi trường, không cộng thêm. Test phụ thuộc biến môi trường của terminal là có giả thiết ẩn (`monkeypatch.delenv`).
- Test pass vô nghĩa: assert luôn đúng (`"@echo …" not in output`, `all(tuple khác rỗng)`), lời gọi thiếu nhiều tham số cùng lúc, ca test không đi vào nhánh cần kiểm. Cách bắt: mutation check, và "chỉ bỏ đúng một giả thiết".
- Chỉ test bất biến mà sai thì không ai thấy hoặc có hậu quả; thứ sai là thấy ngay và vô hại (trình bày) thì kiểm bằng mắt.
- Nối chuỗi ngầm: tiền tố `f` chỉ áp cho đúng chuỗi mang nó.
- Phần tử `Enum` luôn truthy: `if decision:` cho mọi lời từ chối chạy lệnh. So sánh bằng `is`, và có test canh giữ đưa vào cả giá trị sai kiểu (`True`, `"approved"`, `None`).
- `in` trên chuỗi so từng ký tự, không hiểu nghĩa: `"not ask"` không khớp "could not **be** asked". Test về câu chữ so với **hằng số** dùng chung, không đoán cụm từ.
- Thông tin đúng chưa đủ, model còn phải **tin** được: nếu không biết có bước xin phép, nó coi "the user declined" là lỗi môi trường.

**Còn lại trước khi merge:**
- [x] Thử tay REPL và one-shot với Gemini thật
- [x] Commit, mở PR, merge (PR #8)

**Giới hạn đã biết** (chuyển sang danh sách nâng cấp): `write`/`edit` vẫn ghi file không hỏi; `git diff --no-index` đọc được file ngoài project; `.git/config` có thể khiến `git diff`/`git log` chạy chương trình; one-shot vẫn trả exit code 0 khi có lệnh bị từ chối.

---

## PR 4 — Các ca biên của `read` và `edit`

### #3 — Thông báo OVERSIZE sai đơn vị và thiếu offset tiếp theo
- **Nơi xảy ra:** [`tools/read.py:159`](../src/tap/tools/read.py#L159).
- **Bằng chứng:** in ra `has 2 chars`, nhưng 2 là số **dòng** (`file_len`). Thông báo cũng không có `offset=` nên model không biết đọc tiếp từ đâu.
- **Gợi ý:** làm theo định dạng của nhánh `MORE`; nếu dòng bị cắt là dòng cuối thì bỏ phần offset.
- [x] Test → sửa
- **Ghi chú đã học được:**
  - `_render` chỉ nhận `Selection`. Phép cắt `candidate[0][:max_chars]` làm **mất** độ dài gốc, nên `_select_lines` phải ghi nó vào trường mới `line_len` ngay lúc còn cầm dòng chưa cắt.
  - Thêm một trường bắt buộc vào model Pydantic thì **mọi** chỗ tạo object đều phải truyền nó: 16 test `read` và 1 test `skills2` đỏ vì `ValidationError`, không phải vì logic sai. Đoán trước số test còn đỏ (3) rồi mới chạy.
  - `...` là object `Ellipsis`, không phải chỗ trống: `f"{...}"` in ra `"Ellipsis"`, `if ...:` luôn đúng (truthy).
  - `requested_offset` là "dòng này" (dòng bị cắt), `next_offset` là "dòng sau". Trỏ hint về `requested_offset` thì model đọc lại mãi một dòng.
  - In `body` (danh sách dòng) vào thông báo làm output phình gấp đôi: test cũ `test_read_truncates_long_file` bắt được, 3 test mới thì không (fixture quá nhỏ). Luôn chạy cả file.
  - Fixture mà `file_len` trùng số dòng bị cắt sẽ che lỗi đặt nhầm trường. Ca test tốt là ca mà các đáp án sai cho kết quả **khác** đáp án đúng.

### #5 — `apply_edits` bỏ sót các lần khớp chồng lên nhau
- **Bất biến:** *`old` khớp tại đúng một vị trí.*
- **Nơi xảy ra:** [`tools/edit.py:315`](../src/tap/tools/edit.py#L315); `str.count` chỉ đếm các lần khớp **không chồng nhau**.
- **Bằng chứng:** `"aa"` trong `"aaa"` có hai vị trí (0 và 1), nhưng `count` trả về 1, nên edit được áp dụng thay vì báo mơ hồ.
- **Gợi ý:** gọi `find` lần thứ hai, bắt đầu từ `first + 1`.
- [x] Test → sửa (helper `_count_occurrences` đếm theo vị trí bắt đầu, thay cho `str.count`)
- **Ghi chú đã học được:**
  - "Số lần xuất hiện" có hai định nghĩa: không chồng nhau (`str.count`, nhảy `len(sub)`) và theo vị trí bắt đầu (nhảy 1). Bất biến "đúng một vị trí" cần định nghĩa thứ hai. Cùng một lỗi biểu hiện hai mức: `"aaa"` sai hành vi, `"aaaa"` đúng hành vi nhưng sai thông tin ("2 times" thay vì 3).
  - `"ab".find("", pos)` trả về `pos` với mọi `pos ≤ 2`, và `-1` khi `pos > 2`, nên vòng lặp **có dừng** và trả về `len + 1`. Lý do để raise với `sub` rỗng không phải "tránh vòng lặp vô hạn" mà là "không trả về con số vô nghĩa một cách lặng lẽ". Kết luận đúng, lý do vẫn phải chịu được phản ví dụ.
  - Thứ tự kiểm: từng trường riêng lẻ trước (`old` rỗng), quan hệ giữa các trường sau (`old == new`), tìm trong file cuối cùng. Nhờ vậy tiền điều kiện của helper được bảo đảm bởi thứ tự code, không chỉ bởi docstring.
  - Đổi câu chữ thông báo mà test chỉ kiểm `reason` thì test không đỏ: muốn khoá câu chữ thì phải thêm assert trước.

### E — Mô tả tool `edit` lệch với schema
- **Nơi xảy ra:** [`tools/edit.py:155`](../src/tap/tools/edit.py#L155) nói `old_text`, trong khi schema là `edits[].old`/`edits[].new`, và class `Edit` không có `Field(description=...)`.
- **Khái niệm:** model chỉ "nhìn thấy" mô tả và JSON schema; nếu hai thứ này mâu thuẫn, model sẽ đoán sai tên trường.
- [x] Sửa mô tả và thêm description cho từng trường
- [x] Test: in `EditTool().input_schema` và kiểm có description (`test_edit_schema_fields_have_descriptions`, `test_edit_description_mentions_no_unknown_fields`)
- **Ghi chú đã học được:**
  - Docstring đầu file `edit.py` vẫn còn `old_text` sau khi đã sửa mô tả tool, phát hiện lúc dọn dẹp. Đổi tên một khái niệm thì tìm (grep) mọi chỗ nhắc đến nó, kể cả docstring và comment.

### F — Ghi file không nguyên tử
- **Bất biến:** *sau một lần ghi, file hoặc là bản cũ nguyên vẹn, hoặc là bản mới nguyên vẹn, không có trạng thái ở giữa.*
- **Nơi xảy ra:** `tools/write.py:53` và [`tools/edit.py:417`](../src/tap/tools/edit.py#L417). Mở file ở chế độ `"w"` sẽ xoá nội dung **ngay lập tức**, rồi mới ghi.
- **Khái niệm:** ghi nguyên tử bằng cách ghi ra file tạm rồi `os.replace`. Phải đặt file tạm **cùng thư mục** với file đích, vì đổi tên giữa hai ổ đĩa không còn nguyên tử. Trên Windows, `os.replace` lỗi nếu file đang bị chương trình khác mở.
- **Gợi ý:** viết helper dùng chung, ví dụ `tools/_fs.py: atomic_write(path, text)`, rồi gọi nó từ `write` và `edit`.
- [x] Viết helper và test cho helper (`tools/_file_system.py: atomic_write`, `tests/test_file_system.py`)
- [x] Dùng helper trong `write` và `edit`
- **Ghi chú đã học được:**
  - Các bước của `atomic_write`: `mkstemp` cùng thư mục → ghi → `flush` (bộ đệm Python sang OS) → `fsync` (OS xuống đĩa) → **đóng file** (Windows không đổi tên được file còn handle mở) → `os.replace`.
  - Dọn file tạm bằng `except BaseException` để cả Ctrl+C (`KeyboardInterrupt`) cũng được dọn; lỗi khi dọn bị nuốt để không che lỗi gốc, rồi `raise` lại lỗi gốc nguyên vẹn để `write`/`edit` phân biệt theo kiểu lỗi.
  - `newline=""` tắt việc tự đổi `\n` thành `\r\n` trên Windows: `write` giờ ghi đúng từng byte. Đây là thay đổi hành vi, nên ghi vào CHANGELOG.
  - Gọi `os.replace` qua module (không `from os import replace`) để test monkeypatch được, giả lập lỗi khi đổi tên.

Test: 394 → **414** (3 xfail có chủ đích). Docstring đầu file `read.py`/`edit.py` bỏ lịch sử phiên bản, chỉ mô tả hiện trạng.

- [x] Commit, mở PR, merge: PR #9, merge commit `ff86b45`

### Phần 2 — `fix/read-oversize-edges`

Tìm ra khi viết test cho hai ca biên còn sót của #3, và khi rà lại toàn bộ `read`/`edit` ngày 2026-12-21. Mọi mục dưới đây đều **đã chạy thử để xác nhận**.

#### G — `\n` cuối file tạo ra một "dòng ma"
- **Bất biến:** *số dòng mà `read` báo khớp với số dòng mà editor hiển thị.*
- **Nơi xảy ra:** `read.py`, lời gọi `text.split("\n")` trong `ReadTool._run`. `split` coi `\n` là **dấu ngăn cách**, nên k dấu `\n` cho ra k + 1 mảnh. File `"a\n"` thành `["a", ""]`, tức 2 dòng.
- **Bằng chứng:** đọc dòng 91..100 của file 100 dòng có `\n` cuối thì hint báo `offset=101, remaining=1`. Một dòng quá dài nằm cuối file vẫn kèm hint `continue with offset=2`. Đọc tiếp theo hint thì nhận về chuỗi rỗng.
- [x] Test → sửa: helper `_split_lines` bỏ đúng **một** phần tử `""` cuối khi file kết thúc bằng `\n`. Test: `..._trailing_newline_has_no_next_offset`, `..._real_empty_line_after_still_hints_next_offset`, `test_read_hint_absent_when_limit_ends_at_last_line_before_trailing_newline`
- **Ghi chú đã học được:**
  - `\n` có hai cách hiểu: dấu ngăn cách (`split`) và dấu kết thúc (POSIX, editor, `splitlines`). Đặc tả chọn cách hiểu thứ hai.
  - `split` không bao giờ trả về `[]`. `[""]` (một dòng rỗng) khác `[]` (không có dòng nào), và `[""]` là truthy. Với cách tách mới, cả `""` và `"\n"` đều cho `[""]`, nên `"\n"` được coi là file rỗng. Đây là ngoại lệ có chủ ý.
  - Không dùng `splitlines()`, vì nó còn cắt dòng ở `\f`, ` ` (Line Separator)…, làm số dòng lệch so với editor. `rstrip("\n")` thì sửa quá tay: nó xoá luôn dòng rỗng thật, và test `real_empty_line` bắt được lỗi này.
  - Đếm số test đỏ là chưa đủ, phải đọc **lý do** đỏ. Test 1c đỏ vì gõ nhầm `"uft-8"`, và lỗi gõ đó che mất lỗi thứ hai: fixture thiếu `\n` cuối, nên sau khi sửa chính tả, test sẽ xanh mà không kiểm được gì.

#### I — Đếm ký tự ở biên `MAX_CHARS` lệch 1
- **Bất biến:** *`len("\n".join(body)) ≤ max_chars`, và "truncated" chỉ xuất hiện khi dòng thật sự bị mất ký tự.*
- **Nơi xảy ra:** `_select_lines`, ở điều kiện vào nhánh OVERSIZE và trong vòng lặp. Cả hai chỗ đều cộng `+1` cho **mỗi** dòng, trong khi `join` chỉ chèn `\n` **giữa** các dòng, nên luôn thừa 1.
- **Bằng chứng:** với `MAX_CHARS = 10`, một dòng dài đúng 10 ký tự bị báo `truncated … has 10 chars, showing first 10`, dù dòng đã hiện đầy đủ.
- [x] Test → sửa: đếm chính xác, chỉ cộng 1 ký tự cho `\n` từ dòng thứ hai trở đi. Test: `test_read_line_at_exact_cap_is_not_reported_truncated`, `test_read_line_one_over_cap_is_reported_truncated`, `test_read_char_cap_counts_newlines_exactly`, `test_read_char_cap_counts_newline_before_second_line`
- **Ghi chú đã học được:**
  - Lý do có `+1` lúc đầu: các dấu `\n` cũng chiếm chỗ trong output. Nhưng `+1` cho mọi dòng là **cận trên** (an toàn nhưng không chặt), nên sai đúng ở trường hợp vừa khít.
  - Nếu chỉ sửa điều kiện OVERSIZE thì dòng dài đúng `MAX_CHARS` rơi xuống vòng lặp, vòng lặp lấy 0 dòng, và model đọc lại một dòng mãi. Hai chỗ phải sửa cùng nhau.
  - Bất biến của vòng lặp: `running == len("\n".join(candidate[:n_taken]))`. Có thể tạm `assert` nó trong lúc sửa.
  - Lỗi lệch 1 (`n_taken > 1` thay vì `>= 1`) sống sót qua cả suite, vì dòng thứ ba trong fixture luôn đẩy tổng vượt giới hạn. Mỗi cách cài đặt sai cần một fixture cho ra kết quả **khác** đáp án đúng.
  - Sau khi sửa file thì số dòng lệch đi. Khi nhắc tới code, hãy nhắc theo tên hàm hoặc nội dung dòng.

#### J, K, L — `read`/`edit` phản hồi đúng hơn cho model ☑

| | Trước | Sau |
|---|---|---|
| **J. File có BOM** (thường gặp với file tạo bằng editor trên Windows) | `read` hiện cả ký tự BOM vô hình ở đầu dòng 1. Model copy dòng đó sang `edit` thì bị báo `not found`, đọc lại vẫn vậy, nên **kẹt vòng lặp, không sửa được dòng 1** | `read` đọc bằng `utf-8-sig`, bỏ BOM giống `edit`. Model copy gì từ `read` thì `edit` tìm thấy đúng cái đó. BOM vẫn được giữ trong file sau khi sửa |
| **K. `edits: []`** | Báo `Edited … (0 replacements)`, `ok=True`, và ghi lại file dù không đổi gì. Model tưởng đã sửa xong | Bị từ chối ngay ở bước kiểm tham số (`min_length=1` trên `EditArgs.edits`), file không bị đụng tới. Schema gửi Gemini có `minItems: 1`, nên model được báo trước luật này |
| **L. Hai edit cùng `old`** | Báo `overlap; merge them into a single edit`: sai loại lỗi, và lời khuyên "gộp" không làm được khi hai `new` khác nhau | Báo riêng lý do `duplicated`: `edits 1 and 2 replace the same text; keep only one of them`. Ca overlap thật (chồng một phần) giữ nguyên thông báo cũ |

Test: 414 → 421 (sau G và I) → **425** (sau J, K, L; 3 xfail có chủ đích). Docstring/comment của `read.py`, `edit.py` và hai file test đã viết lại theo hiện trạng code; `tests/test_edit_tool.py` được chia lại theo nhóm.

**Phần 2:**
- [x] J, K, L
- [x] CHANGELOG (thay đổi hành vi: `\n` cuối file, đếm ký tự chính xác, BOM, từ chối `edits: []`, lý do `duplicated`); README đồng bộ với code (số test, `read`/`edit`, `/config`, ý nghĩa tên)
- [x] Commit, mở PR, merge: PR #10, merge commit `8b80c09`
- Chuyển sang PR 7, mục H: dọn khoảng trắng cuối dòng và thử tay `read`/`edit` với Gemini thật (2026-12-25 kiểm lại: `read.py` và `tests/test_read_tool.py` vẫn còn dòng có khoảng trắng thừa)

### Mở rộng — phát hiện khi rà lại `read`/`edit`, có thể sửa ở PR khác

Exception chưa bắt trong tool không làm agent sập: `ToolRegistry.execute` bọc mọi lỗi thành `ok=False, "crashed unexpectedly"`. Vì vậy các mục dưới đây chỉ ảnh hưởng tới chất lượng, không ảnh hưởng tới độ ổn định.

| Mục | Tình trạng | Bằng chứng | Hướng / PR đề xuất |
|---|---|---|---|
| **M1. `edit` đổi kiểu xuống dòng của cả file** | ☐ Đã chạy thử, xác nhận | File trộn `b'a\r\nb\nc\n'`, sửa `c` thành `C`, ra `b'a\r\nb\r\nC\r\n'` (dòng 2 bị đổi). File chỉ dùng CR `b'a\rb\rc'` ra `b'a\nb\nC'` (mọi dòng bị đổi). Vi phạm bất biến *"`edit` chỉ thay đúng các đoạn `old`"*: `_detect_line_ending` chọn **một** kiểu cho cả file | Không chuẩn hoá cả file nữa; tìm `old` trên bản đã chuẩn hoá rồi ánh xạ vị trí về file gốc. Phải thiết kế lại phần đọc/ghi của `edit`, nên làm **PR riêng**, khoảng 3–5h |
| **M2. `read` không nhận ra file nhị phân, và đọc cả file vào RAM** | ☐ File nhị phân: đã xác nhận. Kích thước: **chưa kiểm** | `b'\x00\x01PNG\x00'` là UTF-8 hợp lệ nên được trả về như text. `read_text` nạp toàn bộ file **trước khi** áp `limit`/`MAX_CHARS`; `edit` cũng vậy | Có byte NUL thì báo là file nhị phân (cách git làm); chặn theo `stat().st_size`. Làm **PR "độ bền của read"**, khoảng 2–3h |
| **M3. Thông báo AMBIGUOUS không nói các lần khớp nằm ở dòng nào** | ☐ Đã chạy thử | `old text found 2 times; include more surrounding lines`: model phải đọc lại file và tự đoán chỗ | Kèm số dòng của từng lần khớp. Đây là cải tiến, không phải lỗi. Gộp với L vào **PR "phản hồi của edit"** nếu L chưa làm ở phần 2 |
| **M4. Không đọc được phần sau ký tự thứ `MAX_CHARS` của một dòng quá dài** | ☐ Giới hạn thiết kế | Ví dụ file JS đã minify: model chỉ thấy phần đầu dòng | Thêm tham số offset theo ký tự. Đây là tính năng mới, nên đưa vào **danh sách nâng cấp** |

Đã kiểm và không thấy vấn đề: đọc `NUL`/`CON` trên Windows (không treo); symlink (`resolve()` kiểm root trên đường dẫn thật, `atomic_write` ghi vào file thật); `edit` không bắt `OSError` khi **đọc** file (registry đã bọc lại, chỉ là thông báo kém chi tiết hơn).

---

## PR 5 — Độ bền của provider

> **Rút kinh nghiệm từ PR 6, áp dụng trước khi bắt đầu:**
> - Đóng băng phạm vi ở #9, #10, #11. Lỗi mới tìm thấy thì ghi vào danh sách nâng cấp, không sửa luôn.
> - Dùng hết 1.5 lần ước lượng thì dừng lại so phạm vi với kế hoạch.
> - Ước lượng thực tế khoảng 10–14h, không phải 6–8h.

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
- [x] Test cho từng điểm → sửa (`e7bccb9`). Đã chọn:
  - **A** (gợi ý 2): chỉ thêm `UserMessage` khi lần gọi model **đầu tiên** của lượt thành công. Cái giá: tap bị kill trong lúc chờ câu trả lời đầu thì câu hỏi cũng không được lưu.
  - **X** (gợi ý 4): trường mới `AssistantMessage.error` chứa mô tả lỗi; `text` và `thinking` chỉ chứa lời model, nên `MAX_TOKENS` giữ được phần text đã sinh.
- **Bỏ qua có chủ đích** (chủ repo quyết định 2026-12-30, không phải quên): `test_gemini_error_finish_reason_without_parts_is_error` (0 part) và `test_gemini_max_tokens_keeps_text_after_thought_part` (2 part: thought rồi text). Hai test này sẽ khoá lỗi lùi lề (kiểm `finish_reason` nằm **trong** vòng `for part`); lỗi đó chỉ xuất hiện và được sửa trong nhánh này, `main` không có.
- [ ] (Tuỳ chọn) type hint `_make_agent_harness(responses=...)` trong `tests/test_agent.py` thiếu `| Exception`.
- **Ghi chú đã học được:**
  - Retry là chuyện nội bộ của Provider: `generate` chỉ **đọc** `messages`, Agent chỉ **ghi** (append `Assistant`) **sau khi** `generate` trả về. Retry hết lượt → `GeminiProviderError` → Agent bắt ở `except Exception`, `return` trước dòng append → transcript bị bỏ lại `[…, User]`; người dùng gõ tiếp và lại lỗi → `[User, User]`. Đó là gốc của bằng chứng thứ hai ở trên.

### #10 — Throttle cứng 10 RPM
- **Nơi xảy ra:** [`providers/gemini.py:52`](../src/tap/providers/gemini.py#L52); `cli.py` không truyền tham số này, và `Settings` không có.
- **Hậu quả:** mỗi lần gọi model cách nhau ít nhất 6s, nên một lượt 10 vòng mất khoảng 54s chỉ để chờ.
- **Khái niệm:** rate limiting phía client khác với retry khi server trả 429; mỗi cách có được và mất gì.
- **Gợi ý:** thêm `TAP_REQUESTS_PER_MINUTE` vào `Settings`, cập nhật `.env.example`, README và `/config` (mặc định theo Q2).
- [x] Thêm setting, nối vào provider, kèm test (đã có `test_build_wires_thinking_budget` làm mẫu). Theo Q2: `tap_requests_per_minute: float`, mặc định 10, `ge=0`. 5 test viết trước: 3 ở `tests/test_config.py` (mặc định, từ chối số âm, nhận số thập phân), 2 ở `tests/test_cli.py` (30 → khoảng cách 2s; 0 → không chờ). Cột tên trong `/config` nới từ 20 lên 23 ký tự cho vừa `TAP_REQUESTS_PER_MINUTE`.
- **Ghi chú đã học được:**
  - Tham số `requests_per_minute` của `GeminiProvider` có từ commit đầu (`0e51a22`, `git blame`). Lỗi không nằm ở phép tính mà ở **đường nối** `.env → Settings → cli.py → provider` bị đứt hai đoạn, nên mặc định 10 luôn được dùng.
  - Setting là **cận trên**, không phải số lần gọi: số lần gọi do việc cần làm quyết định (model xin tool thì gọi tiếp, `end_turn` thì dừng). Khoảng cách tính từ lúc **bắt đầu** lần gọi trước, nên phần chờ thật là `max(0, 60/r − L)` với L là thời gian model trả lời; khi tắt, tốc độ tối đa khoảng `60/(L + T)` với T là thời gian chạy tool.
  - `0 = không giới hạn` là **quy ước** (giá trị đặc biệt), không phải phép tính: nghĩa đen "gọi ≤ 0 lần" vô dụng, và `60/0` là chia cho 0 nên code tách riêng ca này. Quy ước không tự giải thích được, nên phải ghi rõ trong `.env.example` và README. Vì 0 có nghĩa riêng nên ràng buộc là `ge=0`, không phải `gt=0`.
  - Test đỏ chưa đủ, phải đỏ **vì đúng biến đang thử**. Ba phản ví dụ gặp khi viết: `NameError` do thiếu import `ValidationError`; fake đặt nhầm `tap_max_iterations=0` vẫn đỏ `6.0 == 0.0` nhưng sau khi sửa code sẽ đỏ mãi vì `AttributeError`; `pytest.raises(ValidationError)` cũng thoả khi thiếu API key, nên phải kiểm `errors()[0]["loc"] == ("tap_requests_per_minute",)` (`loc` là tuple).
  - Giá trị thử phải khác mặc định: chọn r = 30 chứ không phải 10, vì 10 trùng mặc định của provider nên test xanh cả khi CLI không truyền gì. Test giá trị mặc định phải cô lập (`chdir(tmp_path)` + `delenv`), nếu không `.env` thật trên máy có thể chen vào.
  - Số liệu thật (session `20261120-085303`): 4 lần gọi model mất 37s, trong đó ≥24s là throttle; người dùng sốt ruột bấm Ctrl+C ở lần gọi thứ 5.
  - 2026-11-19 gặp 429 liên tục: 429 nằm trong `_RETRYABLE_CODES` nên retry 5 lần (≈31s backoff) rồi mới báo lỗi — vô ích nếu là quota theo ngày. Quota tính **theo project**, không theo key (key mới trong project cũ vẫn bị). Chưa đọc được nguyên văn thông báo 429 nên chưa xác định là quota phút hay ngày.

### #11 — Retry không bắt lỗi mạng
- **Nơi xảy ra:** [`providers/gemini.py:104`](../src/tap/providers/gemini.py#L104) chỉ bắt `errors.APIError` và `TimeoutError`.
- **Đã kiểm:** `httpx.ReadTimeout` **không** phải lớp con của `TimeoutError`. Chuỗi kế thừa là `ConnectError → NetworkError → TransportError → RequestError → HTTPError`.
- **Khái niệm:** cây kế thừa exception; bắt lớp cha thì bắt được cả nhóm con. Bắt rộng quá cũng nguy hiểm.
- **Gợi ý:** bắt thêm `httpx.TransportError`; khai báo `httpx` trong `pyproject.toml` vì code import trực tiếp.
- [x] Test: monkeypatch để client ném `httpx.ConnectError` hai lần rồi thành công; dùng lại cách giả `sleep` trong `test_provider_retry.py` (`c7ec2b7`). Thêm so với gợi ý: `LocalProtocolError` và `UnsupportedProtocol` không retry vì lần nào cũng hỏng y như nhau; lỗi cuối nêu tên class (`Gemini request failed: ConnectError: ...`), vì proxy chặn request chỉ trả "403 Forbidden", dễ nhầm với lỗi quyền của Gemini.
- **Ghi chú đã học được:**
  - Retry lọc **hai tầng**: `except (APIError, TimeoutError)` lọc theo **class**, `exc.code in _RETRYABLE_CODES` lọc theo **giá trị**. "Là `ServerError`" không suy ra "được retry" (phản ví dụ 501); "được retry" không suy ra "lỗi server" (429 là `ClientError`).
  - Vòng retry với `max_retries = m`: `range(1, m + 2)` có m + 1 vòng, m lần ngủ (lỗi **hàng rào**: n lần gọi → n − 1 khoảng chờ; `range(a, b)` có b − a phần tử). m = 5: 6 vòng, ngủ 2^5 − 1 = 31s.
  - Mỗi vòng thoát qua 4 cửa: `return` (102), `continue` (116), `raise` (119), exception không bị bắt. Chỉ `continue` sang vòng sau, và vòng cuối (`attempt = m + 1`) bị khoá cửa này → dòng 123 không chạy tới. **Giả thiết ngầm:** vòng `for` chạy ít nhất một lần. Phản ví dụ: m ≤ −1 → `range` rỗng → không gọi API lần nào mà vẫn báo "Max retries exceeded". Hiện không xảy ra vì `cli.py` không truyền `max_retries`; nếu sau này cho cấu hình thì cần lính gác như `ge=1` của `tap_max_iterations` (`config.py`).

Cùng PR: README viết lại theo hiện trạng (retry và giới hạn tốc độ, lỗi provider không vào transcript, bảng cấu hình, mục "Request rate"); CHANGELOG có mục cho #9, #10, #11.

Test: 469 → **494** (#11, #9) → **499** (#10) (3 xfail có chủ đích).

**Còn lại:**
- [ ] Push, mở PR

---

## PR 6 — Session và CLI

**Bất biến được giữ:**
- Mỗi session là một file riêng, không bao giờ bị dùng lại; ID chỉ trỏ được vào thư mục session.
- Sau `/resume X`, `plan_state` là plan ở cuối X; sau `/clear` hoặc `/new`, plan rỗng, và vẫn là đúng object PlanTool đang giữ.

**Đã làm:**

| Phần | Trước | Sau | Commit |
|---|---|---|---|
| #8 ID session | ID theo giây (`YYYYMMDD-HHMMSS`): hai lần `new_session()` liền nhau ra cùng file; `load("../evil")` đọc được file ngoài thư mục | ID ngẫu nhiên `secrets.token_hex(5)` (10 hex); tạo file bằng `touch(exist_ok=False)`, trùng thì rút lại, tối đa `MAX_ID_ATTEMPTS = 10` lần rồi `RuntimeError`; `/sessions` sắp theo mtime; `load`/`open_existing` chỉ nhận ID khớp `[0-9a-f]{10}` (`fullmatch`), sai thì `ValueError`. Bỏ hẳn ID timestamp cũ (các file cũ đã xoá); bỏ `sleep(1.1)` trong test | `9d71559`, `34a1e41` |
| Báo lỗi ID trong CLI | `/resume`, `/show` chỉ bắt `FileNotFoundError`; `ValueError` từ bước kiểm ID mới sẽ làm REPL sập | Bắt `ValueError` và `FileNotFoundError`, in lỗi kèm gợi ý `/sessions`; `/resume` thất bại không đổi agent, file đích, plan | `9945c0b` |
| Tên lệnh | `startswith("/show")` khớp cả `/showabc`, `/resumex` | So **nguyên** từ đầu tiên của dòng bằng `==`; tên lạ báo `Unknown command` | `9945c0b` |
| #6 `/clear` | Chỉ xoá transcript trong RAM rồi ghi tiếp vào file cũ, nên `/resume` mang lại cả phần "đã xoá"; plan không reset | Theo Q3: `/clear` là `/new`. `_cmd_new` gọi `store.new_session()` **trước** (nếu nó ném `RuntimeError` thì chưa gì bị reset), rồi `agent.reset()`, `PlanState.clear()` (sửa tại chỗ) | `9945c0b` |
| Plan khi `/resume` | Giữ plan của session đang mở | Chọn **dựng lại** plan từ transcript thay vì chỉ xoá plan: `plan_steps_from_messages` lấy steps của lần `update_plan` thành công cuối, ghép kết quả theo vị trí `j = i + 1 + k`; gọi **sau** `cancel_pending_tool_calls()` | `9945c0b` |

Cùng PR: `cli.py` được chia thành các mục (`735d165`, không đổi hành vi); `HELP_TEXT`, README và docstring của `cli.py` viết lại theo hiện trạng.

Test: 425 → 470 → **469** sau khi merge `main` (PR #11) (3 xfail có chủ đích). `tests/test_plan.py` có 27 test cho `plan_steps_from_messages` và `PlanState`; `tests/test_cli.py` thêm mục 7 (ID sai), 8 (tên lệnh), 9 (plan và session mới).

**Học được (ngắn):**
- Ghép theo vị trí phải kiểm biên cho **mọi** chỉ số: `j >= len` bị bỏ sót khi một call khác tên đứng trước ở cuối transcript (IndexError), vì call đó bị bỏ qua theo tên trước khi tới chỗ kiểm biên.
- Hàm đúng (bổ đề) chưa đủ: test ở tầng CLI kiểm việc **gọi** nó đúng chỗ, đúng object. Xoá dòng `set_steps` mà suite vẫn xanh là phản ví dụ.
- Giá trị đặt sẵn trước khi chạy lệnh phải khác kết quả kỳ vọng, và tốt nhất mỗi cách sai cho một giá trị riêng (P3 trong test call chưa trả lời).
- Test chỉ kiểm "có dòng X" không bắt được "có thêm dòng sai": thiếu `continue` sau `/clear` làm lệnh rơi xuống `Unknown command` mà test vẫn xanh, nên phải thêm assert phủ định.
- `(x)` không phải tuple, `(x,)` mới là; pydantic duyệt một BaseModel ra các cặp `(tên, giá trị)`.
- Truyền object vào hàm là truyền chính nó: `clear()` phải sửa tại chỗ; gán `plan_state = PlanState()` trong hàm chỉ đổi tên cục bộ.
- Git: thay đổi chưa commit nằm ở thư mục làm việc, không thuộc nhánh nào; `pull --ff-only` từ chối khi sẽ ghi đè file đang sửa.

**Còn lại:**
- [ ] Thử tay: `/showabc`, `/resumex`, `/show`, `/show <id>`, `/clear` rồi `/resume <id cũ>`, `/plan` sau `/resume`
- [x] Merge `main` (PR #11 bỏ `TAP_LANGUAGE`), cập nhật số test trong README, push, mở PR. Đã merge: PR #12, merge commit `6bb479b` (2026-12-25)

---

## PR 7 — Prompt và dọn dẹp

### D — Prompt không có thông tin môi trường
- **Vấn đề:** model không biết OS, shell hay ngày hiện tại. Tool tên là `bash` nhưng trên Windows lại chạy `cmd.exe`.
- **Gợi ý:** thêm một khối `<environment>` gồm OS (`platform.system()`), shell thực tế, thư mục làm việc và ngày. Lưu ý `test_prompt.py` có thể đang so khớp chuỗi.
- **Bằng chứng thật:** session `20261120-085303`, model gọi `ls -la` → lỗi trên `cmd.exe` → tốn thêm 1 vòng gọi model mới chuyển sang `dir`. Session `20261119-135737`, model đoán `read("readme")` → không tìm thấy (không biết trong thư mục có file gì).
- **Bằng chứng thêm (2026-12-30, khi thử tay PR 5):** chỉ gõ `hi`, model tự gọi `ls -la` (lỗi trên `cmd.exe`) rồi `dir`, tức 3 lần gọi model cho một lời chào (với throttle 10 RPM là chờ ít nhất 12s). Cả hai lệnh nằm trong allowlist nên chạy không hỏi, đúng thiết kế của lớp xin phép.
- **Liên quan, cùng sửa ở prompt:** model dùng tool cho cả lời chào. Theo thinking, nó tự chọn "xem project cho có bối cảnh"; `IDENTITY` trong `prompt.py` không bảo làm vậy nhưng cũng không cấm. Gợi ý: thêm nguyên tắc kiểu *"Only use tools when the task needs real data; answer greetings and small talk directly."* Thư mục làm việc trong khối `<environment>` cũng cho model bối cảnh mà không cần tự `dir`. Một lần chào chưa đủ kết luận: thử vài lần trước và sau khi sửa.
- [ ] Test → sửa

### N — `load_settings` báo nhầm "thiếu key" khi một setting khác sai giá trị
- **Bất biến bị vi phạm:** *chỉ hỏi API key khi lỗi thật sự là thiếu key.*
- **Nơi xảy ra:** `load_settings` trong [`cli.py`](../src/tap/cli.py) bắt **mọi** `ValidationError` và coi là thiếu key: in "GEMINI_API_KEY was not found", hỏi key, hỏi model.
- **Bằng chứng (2026-12-30, đã chạy thử):** `.env` có key, đặt `TAP_REQUESTS_PER_MINUTE=-1`, chạy `uv run tap` → báo không tìm thấy key và hỏi key. Theo code (chưa chạy tới bước này): nhập key xong `Settings()` vẫn lỗi → in "Configuration still failed after entering the key" kèm lỗi pydantic, thoát với mã 1. Lỗi có từ trước PR 5: `TAP_MAX_ITERATIONS=0` hay `TAP_THINKING=abc` cũng bị y như vậy; `TAP_REQUESTS_PER_MINUTE` chỉ thêm một cách nữa để gặp.
- **Khái niệm:** một `ValidationError` mang **danh sách** lỗi, mỗi lỗi có `loc` (field nào) và `type` (vi phạm gì), như đã dùng trong test của #10.
- **Gợi ý:** chỉ hỏi key khi mọi lỗi trong `e.errors()` đều là `type == "missing"` ở `loc == ("gemini_api_key",)`; còn lại in lỗi rõ ràng (tên biến, giá trị, ràng buộc) và thoát, không hỏi gì.
- [ ] Test `test_load_settings_invalid_setting_reports_error_without_prompt` (key có, `TAP_REQUESTS_PER_MINUTE=-1`, `input` bị thay bằng hàm ném lỗi nếu được gọi) → sửa. Giữ xanh `test_load_settings_missing_key_asks_only_key_and_model`.

### H — Việc vặt
- [ ] Dọn khoảng trắng cuối dòng còn sót từ PR 4 (`tools/read.py`, `tests/test_read_tool.py`)
- [ ] Thử tay `read`/`edit` với Gemini thật (còn từ PR 4): đọc file có một dòng rất dài (model có đọc tiếp bằng `offset=` không); edit `"aa"` trong `"aaa"` (model có thêm ngữ cảnh sau lỗi ambiguous không)
- [ ] Chuyển `pytest` từ `dependencies` sang nhóm `dev` trong `pyproject.toml`
- [ ] Khai báo `python-dotenv`, vì code import trực tiếp (`httpx` đã khai báo ở PR 5, #11)
- [ ] Dọn chuỗi tiếng Việt còn sót: `tools/plan.py:62`, `tools/_paths.py:47`, và comment trong một số file test
- [x] README: sửa số test (158 → số thực tế, nay là 425, làm ở PR 4 phần 2); argparse: bỏ chữ "(v4)" (đã kiểm: `src/` không còn chuỗi này)
- [ ] CHANGELOG: thêm mục `[0.4.1]` liệt kê các bản sửa

---

## Điều kiện để chuyển sang nâng cấp

- [ ] Toàn bộ test pass; test suite chạy dưới 10s; `test_bash_timeout` dưới 3s
- [ ] Chạy tay một kịch bản thật: đọc file → sửa → chạy test → Ctrl+C giữa chừng → gõ tiếp → `/resume`
- [x] Chốt Q1 (2026-12-10: làm trong PR 3)
- [ ] Chốt Q4

## Danh sách nâng cấp (sau đợt này, chưa ước lượng)

- Lớp xin phép cho `write` và `edit` (phần `bash` làm trong PR 3, B4). **Ưu tiên cao nhất:** ghi file không hỏi là gốc của các lỗ `git.bat`, `conftest.py` và `.git/config` ghi ở PR 3
- Rủi ro cấu hình git: `.git/config` nằm trong project nên `write`/`edit` ghi được; một số mục (vd `diff.external`) khiến `git diff`/`git log -p` (đang được allow) chạy chương trình tuỳ ý
- One-shot: cờ `--yes`, hoặc file chính sách allowlist theo dự án cho script/CI (chỉ cần truyền một hàm `ask` khác)
- One-shot "fail loud": có lệnh bị từ chối thì gom lại, in tóm tắt ở cuối (sau câu trả lời) và trả exit code khác 0 (hiện `run_one_shot` chỉ báo lỗi khi gặp `agent_error`, nên CI sẽ báo thành công; câu trả lời cuối của model cũng có thể mô tả kết quả "như thể đã chạy")
- `git diff --no-index <a> <b>` khớp allowlist nhưng so sánh được hai file bất kỳ trên đĩa, tức đọc được file ngoài project. Cách sửa nhỏ: thêm điều kiện loại trừ token `--no-index`, cùng kiểu `--output`
- Hiển thị: thêm lý do vào dòng `✗ bash` (cần thêm trường vào `ToolCallEndEvent`); tuỳ chọn ẩn/thu gọn thinking; làm mờ thinking ở one-shot khi `stderr.isatty()`
- Lập luận của model lọt vào câu trả lời. Session `20261216-153150` (dòng 7 và 9): `thinking` rỗng, còn `text` chứa đoạn lập luận tiếng Anh ("Ah… Wait, why did that happen?") dính liền vào câu trả lời tiếng Việt ("…their request.Lệnh…"). Giả thuyết (chưa kiểm): Gemini trả lập luận thành part văn bản **không** có cờ `thought=True`, nên `_parse_response` ([`providers/gemini.py`](../src/tap/providers/gemini.py)) xếp nó vào `text`, rồi `"".join` nối các part mà không có dấu phân cách. Kiểm trước khi sửa: tạm log số part và cờ `thought` của từng part. Liên quan: phần thinking tóm tắt luôn bằng tiếng Anh, vì chỉ thị ngôn ngữ trong `prompt.py` chỉ áp cho câu trả lời
- Sandbox ở tầng hệ điều hành cho `bash` (giới hạn thiệt hại khi các lớp kiểm tra đều sai)
- Đổi tên `_is_dangerous` thành `is_dangerous` (đang được `permissions.py` import dù có dấu `_`)
- Quản lý context: đếm token, cắt kết quả tool cũ, compaction
- Streaming: đổi Protocol của provider để trả về delta
- Lưu plan vào session
- Provider thứ hai (OpenAI hoặc Anthropic)
- Dispatch lệnh slash bằng bảng tra (dict tên lệnh → hàm) thay cho chuỗi `if` trong `run_repl` ([`cli.py`](../src/tap/cli.py)): tách `name, arg` một lần, tra bảng; bí danh là hai khoá cùng trỏ một hàm; sinh `HELP_TEXT` từ bảng và thêm test "help khớp bảng". Cần một object ngữ cảnh chung (agent, store, current_session, plan_state, settings) và quy ước trả về để `/exit` thoát vòng lặp, vì các hàm lệnh hiện nhận tham số khác nhau và một số đổi `current_session`. PR 6 chọn cách nhỏ hơn (so từ đầu tiên của dòng bằng `==`) để sửa bug `startswith` (`/showabc`, `/resumex`) mà không kéo PR sửa lỗi thành refactor
- Lệnh lạ gần giống lệnh thật: gợi ý "Did you mean …?" (ví dụ `/showabc` → `/show`)
- Cách xem ID để `/resume` thuận tiện hơn (hiện phải gõ `/sessions` rồi chép ID 10 hex)
- `list_sessions` liệt kê mọi file `*.jsonl`, kể cả file có tên mà `/resume` từ chối (không phải 10 hex): lọc theo `SESSION_ID_PATTERN` hoặc đánh dấu
- Dọn mã kế hoạch "bug #1"/"bug #7" còn trong comment: `agent.py`, `tests/test_agent.py`, `tests/test_gemini_parse.py`, `tests/test_harness.py`
- Rà lại câu báo lỗi của `storage.py` và `cli.py` cho thống nhất
- Cân nhắc ID 16 hex thay cho 10 (10 hex = 40 bit; tính xác suất trùng theo bài toán ngày sinh với số session dự kiến)
- `tests/test_cli.py`: tách phần dựng X/Y/agent lặp lại ở 6 test `/resume` thành helper `_resume_setup`

---

## Nhật ký

| Ngày | Máy | Việc đã làm | Học được |
|---|---|---|---|
| 2026-11-17 | công ty | Lập kế hoạch; xác nhận lại lỗi #1–#11 bằng chạy thử; phát hiện #1b | — |
| 2026-11-17 | công ty | PR 0: baseline, tách 2 commit (code / tài liệu), đặt danh tính git local, cấu hình push bằng token cá nhân | Author (`user.name`/`email`) khác danh tính đăng nhập (credential); repo public chỉ cho đọc, ghi cần quyền collaborator; CRLF/LF với `autocrlf` |
| 2026-11-18→20 | công ty | Học nền cho PR 1 qua câu hỏi kiểm tra: transcript, sinh ID, lần theo Ctrl+C, cây exception, Harness/Agent; phân tích session thật; gặp 429 ngày 19 | Tóm tắt ở mục PR 1; ghi chú #10, D |
| 2026-11-23 | công ty | Bài 0 (câu 503): lần theo vòng retry của `generate`, vai trò người phiên dịch, model không có trí nhớ, `max_iterations` và `max_retries` | Lỗi hàng rào (dính 2 lần); ca tập rỗng làm "never reached" sai; lọc exception theo class và theo giá trị; kết luận đúng nhưng lý do phải chịu được phản ví dụ. Ghi chú ở #9, #11 |
| 2026-12-09→10 | công ty | PR 1: sửa #1 (Agent + Provider), #1b (oracle), #7 (`/resume`); thử tay với Gemini thật; 3 commit `83a0376`, `bfb8876`, `8c8df04` | Vấn đề oracle; test phải fail đúng lý do; `finally` không chạy khi bị kill; thứ tự vá sau `set_on_message` (chứng minh bằng bất biến RAM = file) |
| 2026-12-14 | công ty | PR 3 phần B: chốt B1–B4 và allowlist; sửa `ask_in_terminal` (escape ký tự điều khiển + cảnh báo); bước block của `classify`; xác nhận lỗ `git.bat` của cmd.exe | Hiển thị phải là đơn ánh (in thẳng `\r` thì hai lệnh khác nhau trông như nhau); test pass vô nghĩa khi ca test bắt đầu bằng lệnh không nằm trong allowlist; `"r\r"` khác `r"\r"`; list khác tuple khi so `==`; an toàn nằm ở lớp bọc ngoài model, không nằm trong model |
| 2026-12-15→16 | công ty | PR 3 phần B: vá `NoDefaultCurrentDirectoryInExePath` (vá trước, test sau + mutation check); nối lớp xin phép vào CLI (`_pick_ask`, `ask` bắt buộc); sửa câu từ chối cho đúng ở one-shot; tách dòng thông báo cho dễ đọc; bỏ mã kế hoạch (PR/B4/…) khỏi comment; README, CHANGELOG | Vá trước rồi tạm gỡ bản vá để thấy test đỏ cũng chứng minh được test có tác dụng; `env=` thay toàn bộ môi trường; test phụ thuộc biến môi trường của terminal; assert luôn đúng và lời gọi thiếu nhiều tham số cùng lúc làm test xanh vô nghĩa; tiền tố `f` chỉ áp cho một chuỗi |
| 2026-12-16 | công ty | PR 3 phần B: `ask` trả về `Decision` (viết test trước, sửa `src/` hai nhịp để thấy lỗi gộp lý do thành test đỏ); hằng số lý do; mô tả tool `bash` nhắc bước xin phép; rút gọn docstring test; ghi lỗi lập luận lọt vào `text` sang danh sách nâng cấp | Enum luôn truthy; test câu chữ so với hằng số; model cần biết cơ chế tồn tại mới tin thông tin đúng |
| 2026-12-18 | công ty | PR 4: F (`atomic_write` + test, dùng trong `write`/`edit`), E (mô tả và description của `edit`); viết test cho #5 (helper `_count_occurrences`) và #3, commit `wip` khi hết giờ | Thứ tự `flush` → `fsync` → đóng → `os.replace`; `newline=""` tắt dịch xuống dòng; `except BaseException` để dọn file tạm cả khi Ctrl+C |
| 2026-12-19→20 | nhà | PR 4: nối `_count_occurrences` vào `apply_edits`, kiểm `empty_old` trước `no_operation`, helper raise với `sub` rỗng; `line_len` + hint OVERSIZE; dọn docstring/comment/khoảng trắng; Smart App Control chặn `pytest.exe` nên chạy `uv run python -m pytest` | `find("")` vẫn dừng, nên lý do raise là "không trả số vô nghĩa"; `Ellipsis` truthy; cắt chuỗi làm mất thông tin nên phải mang theo trong `Selection`; fixture phải làm các đáp án sai khác đáp án đúng |
| 2026-12-21 | công ty | PR #9 đã merge (`ff86b45`). PR 4 phần 2 trên `fix/read-oversize-edges`: G (`_split_lines`), I (đếm ký tự chính xác ở biên); 7 test mới; viết lại docstring/comment của `read.py` và file test; rà lại `read`/`edit`, tìm ra J, K, L và M1–M4 | `\n` là dấu ngăn cách hay dấu kết thúc; `[""]` khác `[]`; `+1` là cận trên chứ không phải giá trị chính xác; bất biến vòng lặp; test đỏ phải đỏ đúng lý do; số dòng lệch sau khi sửa file |
| 2026-12-21 | công ty | PR 4 phần 2 merge (PR #10, `8b80c09`) | — |
| 2026-12-22 | công ty | Ngoài kế hoạch, nhánh `chore/remove-language-option` (worktree riêng, không đụng PR 6 đang dở): bỏ `TAP_LANGUAGE`, chỉ giữ chế độ trả lời theo ngôn ngữ người dùng; test viết trước và đỏ đúng lý do; thử tay tiếng Việt với Gemini thật. Bổ sung bằng chứng cho #10 và D | Worktree là thư mục làm việc thứ hai của cùng repo; thay đổi chưa commit đi theo khi chuyển nhánh; `extra="ignore"` giữ cho `.env` cũ vẫn chạy; `monkeypatch.delenv` trên biến chưa tồn tại không ghi nhận gì để khôi phục; cùng prompt nhưng model có thể chọn hành động khác, một mẫu không đủ để kết luận |
| 2026-12-22 | công ty | PR 6: #8 ở `storage.py` (ID ngẫu nhiên, không dùng lại file, kiểm ID); chia `cli.py` thành các mục; 2 commit `9d71559`, `735d165` | Bài toán ngày sinh cho va chạm ID; `touch(exist_ok=False)` tạo-hoặc-báo-lỗi trong một bước; `fullmatch` thay cho `match`/`$` |
| 2026-12-23→24 | công ty | PR 6: CLI báo lỗi ID; so tên lệnh nguyên từ; chọn hướng dựng lại plan khi `/resume` (`plan_steps_from_messages`, 27 test); tìm ra IndexError khi call khác tên đứng cuối transcript; `PlanState.clear`, `/clear` = `/new` | Ghép theo vị trí và kiểm biên cho mọi chỉ số; sửa tại chỗ khi object được dùng chung |
| 2026-12-25 | công ty | PR 6: 6 test CLI (470 test), phát hiện thiếu `continue` sau `/clear`; `HELP_TEXT`, README, docstring `cli.py`; 3 commit `34a1e41`, `9945c0b`, `94085e7`. Ước lượng 3–4h, thực tế 3 ngày: thêm hướng dựng lại plan, lỗi mới tìm thấy giữa chừng, và refactor | Test tầng CLI kiểm việc nối, không chỉ hàm; giá trị đặt sẵn phải khác kỳ vọng; assert phủ định; `(x,)` mới là tuple; thay đổi chưa commit không thuộc nhánh nào |
| 2026-12-25 | ? | PR 6 merge (PR #12, `6bb479b`). PR 5: #11, retry `httpx.TransportError` trừ `LocalProtocolError`/`UnsupportedProtocol`, lỗi cuối nêu tên class, khai báo `httpx`; commit `c7ec2b7` | Xem ghi chú ở #11 |
| →2026-12-29 | ? | PR 5: #9, chọn A (chỉ thêm `UserMessage` khi lần gọi đầu thành công) + X (trường `AssistantMessage.error`); commit `e7bccb9` (2026-12-29) | Xem ghi chú ở #9 |
| 2026-12-29 | công ty | PR 5: #10, chốt Q2 (giữ 10); `TAP_REQUESTS_PER_MINUTE` nối vào provider; 5 test viết trước; cột `/config`; README viết lại theo hiện trạng (số test, retry và giới hạn tốc độ, lỗi provider không vào transcript); CHANGELOG cho #9, #10, #11 | Setting là cận trên; 0 là quy ước, phải ghi trong tài liệu; test phải đỏ vì đúng biến (3 phản ví dụ, xem #10); `errors()[0]["loc"]` là tuple; `git blame` tìm nguồn gốc một dòng |
