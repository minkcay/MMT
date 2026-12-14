# LAN Chat & File Sharing (Python Socket)

## Install

Yêu cầu: **Python 3.8 trở lên**.

```bash
pip install prompt_toolkit
```

Chạy trên Windows, macOS và Linux. Không cần cài gì khác.

## Run

```bash
python chat.py --name Quan --port 5000
```

| Tham số | Bắt buộc | Mặc định | Ý nghĩa |
| --- | --- | --- | --- |
| `--name` | có | không | Tên hiển thị. **Mỗi người một tên riêng** (trùng tên sẽ không thấy nhau). Ký tự `\|` bị bỏ. |
| `--port` | không | `5000` | Cổng TCP để nhận chat và file (1-65535). |

Cổng UDP 9999 là cố định và dùng chung nên không cần cấu hình.

### Chạy nhiều bản trên cùng một máy (để tự test)

Mở mỗi bản trong một terminal riêng, **tên khác nhau và `--port` khác nhau**:

```bash
python chat.py --name Quan --port 5001
python chat.py --name Minh --port 5002
python chat.py --name Huy  --port 5003
```

### Chạy trên nhiều máy

1. Các máy phải **cùng một mạng LAN / Wi-Fi** (cùng subnet).
2. Mỗi máy chạy `python chat.py --name <tên riêng>` (có thể dùng chung cổng mặc định 5000).
3. Nếu tường lửa hỏi, cho phép Python truy cập mạng; cần mở **UDP 9999** và cổng **TCP** đang dùng.

### Các lệnh

| Lệnh | Tác dụng |
| --- | --- |
| `/list` | Danh sách người đang online (có số thứ tự) |
| `/chat <tên hoặc số>` | Mở chat với một người, hoặc chuyển sang người khác |
| *(gõ chữ rồi Enter)* | Gửi tin nhắn cho người đang chat |
| `/send <file>` | Gửi file cho người đang chat (vẫn chat được trong lúc gửi) |
| `/leave` | Đóng cuộc chat hiện tại |
| `/status online` hoặc `/status away` | Đổi trạng thái |
| `/help` | Xem lệnh |
| `/quit` | Thoát (hoặc `Ctrl+C` / `Ctrl+D`) |

Thanh dưới cùng của terminal hiện người đang chat và tiến trình các file đang gửi/nhận, ví dụ `Chat: Minh | Sending slides.pdf [###-------] 30%`.

File nhận được lưu trong `downloads/<tên của bạn>/`. Nếu trùng tên, file được lưu thành `filename (1).ext`.

## Test

### 1. Test nhanh trên một máy (khoảng 2 phút)

Mở 3 terminal và chạy ba lệnh ở mục trên (Quan 5001, Minh 5002, Huy 5003). Chờ khoảng 3 giây, rồi:

| Bước | Làm gì | Kết quả đúng |
| --- | --- | --- |
| 1 | Ở Quan gõ `/list` | Thấy Minh và Huy, có số thứ tự |
| 2 | Ở Quan gõ `/chat Minh`, rồi gõ `xin chào` | Quan thấy `[*] Connected to Minh (...)` và `[Quan] xin chào`|
| 3 | Ở Minh gõ `/chat Quan`, rồi gõ `chào lại` | Quan thấy `[Minh] chào lại` |
| 4 | Ở Huy gõ `/chat Quan`, gửi 2 tin | Quan (đang chat với Minh) thấy `New message from Huy (1 unread)`, rồi `(2 unread)`|
| 5 | Ở Quan gõ `/chat Huy` | `[*] Switched to Huy — 2 unread:` kèm 2 tin |
| 6 | Ở Quan **gõ dở** một câu (chưa Enter), nhờ Minh gửi tin | Tin hiện phía trên, câu gõ dở vẫn còn nguyên |
| 7 | Ở Quan `/chat Minh`, gõ `/send file.pdf` | Có thanh tiến trình và dòng `... 100%  Done.`; Minh nhận được file ở `downloads/Minh/` |
| 8 | Ở Quan gõ `/leave` | Minh thấy `[*] Quan closed the chat` |
| 9 | Thoát Huy (`/quit`) | Sau tối đa 10 giây Quan thấy `[*] Huy offline` |


### 2. Các trường hợp lỗi nên thử

| Tình huống | Kết quả đúng |
| --- | --- |
| `/send` khi chưa `/chat` ai | `[!] Chưa chat với ai...` |
| `/send` file không tồn tại | `[!] Không tìm thấy file: ...` |
| Gửi file cùng tên hai lần | File thứ hai lưu thành `filename (1).ext` |
| Gửi file rỗng, hoặc tên file có dấu `\|` | Vẫn nhận được |
| Tắt bên gửi khi đang gửi file lớn | Bên nhận báo lỗi và **xoá file dở** |
| Chạy hai bản cùng `--port` | `Không mở được cổng TCP ...`, gợi ý dùng `--port` khác |
| Bên kia `/leave` hoặc thoát | `[*] <tên> closed the chat`, bạn quay về dòng lệnh |
| Chương trình bị kill/crash khi đang nhận file | Lần chạy sau tự xoá các file `.part` còn sót |

### 3. Xem gói tin bằng Wireshark

Chạy nhiều bản trên một máy thì bắt gói trên card **loopback** (`lo` trên Linux, *Npcap Loopback Adapter* trên Windows).

- Bộ lọc `udp.port == 9999`: thấy gói `HELLO|<tên>|<tcp_port>|<status>` lặp lại mỗi 3 giây.
- Bộ lọc `tcp.port == 5001`, chuột phải chọn *Follow → TCP Stream*: thấy `CHAT|...`, `MSG|...`, và với kết nối gửi file là `FILE|...` rồi dữ liệu và `OK`.

## Xử lý sự cố

| Triệu chứng | Nguyên nhân hay gặp và cách xử lý |
| --- | --- |
| `ModuleNotFoundError: prompt_toolkit` | Chưa cài thư viện: `pip install prompt_toolkit` |
| `/list` không thấy ai (khác máy) | Hai máy khác mạng/subnet; Wi-Fi bật chế độ cô lập thiết bị (AP isolation); đang bật VPN; tường lửa chặn UDP 9999 |
| `/list` không thấy ai (cùng máy) | Hai bản trùng `--name`, hoặc chưa đợi đủ 3 giây |
| `Không mở được cổng TCP` | Cổng đang bị chương trình khác dùng, đổi `--port` |
| `/chat` báo không kết nối được | Tường lửa chặn cổng TCP của máy kia; hoặc người đó vừa thoát |

## Cấu trúc và giao thức

```
chat.py     toàn bộ chương trình (UDP discovery, TCP chat, gửi file, giao diện)
README.md   tài liệu này
downloads/  file nhận được, chia theo tên người dùng (tự tạo)
```

```
UDP  HELLO|<tên>|<tcp_port>|<status>                          mỗi 3 giây, hết 10 giây không nghe = offline
TCP  CHAT|<tên>\n                                             gói đầu của kết nối chat
     MSG|<độ dài>\n<nội dung UTF-8>                            một tin nhắn
     FILE|<tên người gửi>|<kích thước>|<tên file>\n<dữ liệu>   kết nối riêng cho mỗi file
     OK\n                                                     bên nhận báo đã lưu xong file
```

Đóng chat không có gói riêng: bên nào đóng socket thì bên kia đọc được dữ liệu rỗng (EOF).
