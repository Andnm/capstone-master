# Lịch sử xây dựng lịch lễ và sự kiện — tháng 08/2026

Bản ghi từ ROADMAP. Số đếm, phạm vi thành phố và tình trạng MySQL trong từng đoạn tương ứng với thời điểm cập nhật.

- [x] Tạo `data/vn_holidays.csv` (lễ Việt Nam, quy đổi âm→dương, phủ tới hết năm dự báo).
      Phủ 2026-2028 (11 ngày lễ luật định/năm theo Điều 112 Bộ luật Lao động 2019, Tết Nguyên Đán
      tính đủ 5 ngày). Ngày âm lịch (Tết, Giỗ Tổ Hùng Vương) đã quy đổi sang dương lịch và đối chiếu
      với lịch chính thức 2026. Lịch Tết và ngày liền kề Quốc khánh 2027-2028 được ghi rõ là
      dự kiến trong CSV, cần đối chiếu lại khi Chính phủ công bố lịch nghỉ từng năm. Schema đã mở
      rộng thêm mã sự kiện, loại, phạm vi/city chuẩn hóa, trạng thái và URL nguồn để dùng cho Phase 3.
      Đã bổ sung các sự kiện địa phương nằm trong phạm vi này: Ngày hội Du lịch TP.HCM, Lễ hội
      Du lịch Hà Nội, DIFF Đà Nẵng và Lễ hội Dinh Cậu Phú Quốc. Mỗi ngày sự kiện là một dòng; lịch
      Dinh Cậu tương lai được đánh dấu `provisional` vì quy đổi từ quy luật 15-16/10 âm lịch và phải
      xác nhận lại khi địa phương công bố kế hoạch.
      **Cập nhật 2026-08-01 (tự tra cứu, không chỉ dựa `source_url` có sẵn):** đã verify 3 nguồn
      cũ (Quốc khánh liền kề, Lễ hội Du lịch Hà Nội, DIFF mốc đầu/cuối — đều đúng) và phát hiện 2
      link hỏng (Ngày hội Du lịch TP.HCM, Dinh Cậu — cần thay nguồn khác khi có). Bổ sung thêm 44
      dòng sự kiện mới, khớp cả 5 thành phố: Lễ hội Áo dài TPHCM (6-8/3/2026, cao điểm) + ITE HCMC
      (27-29/8/2026); VITM Hà Nội (9-12/4/2026); Lễ hội Quán Thế Âm Đà Nẵng (4-7/4/2026, tính thêm
      2027/2028 qua quy đổi lịch âm) + 2 giải marathon quốc tế Đà Nẵng (22/3 và 17-19/7/2026);
      Festival Biển Nha Trang (17-19/7/2026 — lần đầu Nha Trang có sự kiện trong bảng); Vietnam
      International Flute Festival Phú Quốc (23-28/7/2026, lần đầu tổ chức ở đảo) + Lễ hội Đình
      Thần Dương Đông (2 đợt/năm, quy đổi lịch âm cho cả 2026-2028). Toàn bộ ngày lịch dương của
      sự kiện mới đều lấy từ tìm kiếm thực tế có nguồn, không suy đoán; ngày lịch âm đối chiếu chéo
      bằng `lunarcalendar`. Sự kiện lịch dương chỉ có dữ liệu 2026 (marathon/hội chợ/Áo dài/Festival
      Biển/VITM không có quy luật để suy ra năm sau) — 2027/2028 để trống, bổ sung khi có công bố.
      **Vòng 2 (cùng ngày, sau khi được yêu cầu tìm "càng nhiều càng tốt" thay vì dừng ở mức đều
      giữa các thành phố):** thêm 23 dòng nữa (96→119) qua tìm kiếm sâu hơn từng thành phố — Nha
      Trang: Marathon Báo Tiền Phong (27-29/3) + VnExpress Marathon (7-9/8, trước đó chỉ có Festival
      Biển); Hà Nội: Techcombank Marathon (4/10), Lễ hội Sen (26-28/6), Lễ hội hoa Anh đào Nhật-Việt
      (29-31/3); TP.HCM: Lễ hội Âm nhạc/Hò Dô (20-21/6) + Vietnam International Fashion Week
      (18-21/6, trùng tuần với lễ hội âm nhạc — 2 sự kiện thật trùng lịch, không phải lỗi); Đà Nẵng:
      IRONMAN 70.3 (10/5 — lúc đầu tìm nhầm sang Nha Trang, sự thật ở Đà Nẵng); Phú Quốc: VTV Phú
      Quốc Marathon (10/3 âm lịch — trùng đúng ngày Giỗ Tổ Hùng Vương vì lễ cố tình xếp vào kỳ nghỉ
      lễ dài, 2 event_code khác nhau nên không xung đột khoá). **Đã loại có chủ đích:** Lễ Hội Mặt
      Trời Bà Nà Hills (10/4-31/8, kéo dài ~5 tháng — gắn cờ "festival" cho gần nửa năm sẽ làm loãng
      tín hiệu, không phải sự kiện rời rạc); countdown Giao thừa Hà Nội/Đà Nẵng (trùng ngày với
      `new_year` đã có sẵn, không thêm tín hiệu mới).
      **Vòng 3 (phát hiện lỗi định hướng tìm kiếm):** phần lớn sự kiện tìm được ở vòng 1-2 là sự
      kiện ĐÃ DIỄN RA trước "hôm nay" (2026-08-01/05) — vì crawl chỉ bắt đầu từ đầu 8/2026, mọi
      `checkin_date`/`observed_at` trong dataset thật sự sẽ KHÔNG BAO GIỜ rơi vào trước mốc đó, nên
      65/161 dòng hiện tại là "chết" với pipeline (không có tác dụng, chỉ tốn chỗ, không hại gì khi
      giữ lại). Đã tìm lại có chủ đích trong đúng khung còn hữu ích (từ nay tới hết 2027): thêm
      Da Nang Christmas Market (4-6/12), Triển lãm Ảnh Nghệ thuật Nha Trang (24/9), Symphony of the
      Sea mùa 2 Phú Quốc (1/11), Lễ hội Thiết kế Sáng tạo Hà Nội (20/11-10/12) + Ngày Văn hóa Việt
      Nam tại Hà Nội (21-24/11), Tuần lễ Du lịch TP.HCM lần 6 (4-12/12), và Tết Trung Thu (15/8 âm
      lịch, national — quy đổi cho cả 2026-2028). Kết quả: 96/161 dòng nằm trong hoặc sau hôm nay,
      mỗi thành phố có ≥2 sự kiện dùng được thật sự. Bài học: khi tìm sự kiện tương lai, phải chỉ
      định rõ khung thời gian trong câu search (vd "cuối năm 2026"), không search chung chung
      "sự kiện 2026" — dễ trúng bài báo tường thuật sau sự kiện (đã qua) hơn là thông báo trước.
      **Vòng 4 (2026-08-05, đổi thành phố scope):** thay Đà Nẵng, Nha Trang → Vũng Tàu, Đà Lạt
      (giữ HCM, Hà Nội, Phú Quốc — xem CLAUDE.md mục 2). Xoá sạch 36 dòng city=Nha Trang/Đà Nẵng,
      thêm 29 dòng Vũng Tàu/Đà Lạt qua tìm kiếm thực tế: **Vũng Tàu** — VnExpress Marathon (30/8/2026,
      lần đầu tổ chức, đúng trong tuần tới), Lễ hội Nghinh Ông - Đình Thần Thắng Tam (16-18/8 âm lịch,
      tính cả 2026-2028 qua `lunarcalendar`), Lễ hội Dinh Cô (10-12/2 âm lịch, 2026 đã qua nên chỉ giữ
      2027-2028). **Đà Lạt** — chỉ có Festival Hoa Đà Lạt lần XI (khai mạc 19/12, bế mạc+countdown
      31/12/2026, dùng khung "trọng tâm" thay vì span 9 tháng theo lịch tổng — cùng lý do loại Bà Nà
      Hills trước đó); tìm thêm không ra sự kiện tương lai nào khác đủ cụ thể (2 giải chạy Dalat Ultra
      Trail 27-29/3 và Music Night Run 5/6 đều đã qua trước hôm nay; Lễ hội Hoa Cỏ Hồng không có ngày
      chính thức, chỉ là mùa hoa nở tự nhiên — không bịa ngày). Đà Lạt do đó mỏng hơn các thành phố
      khác (1 sự kiện so với 3-5) — chấp nhận vì dựa evidence thật, không cố ép cho đều. Đã cập nhật
      CHECK constraint `chk_vn_holidays_scope_city` trên bảng MySQL thật (đang trống, an toàn đổi) và
      `_KNOWN_CITIES` trong `transform.py`. Kết quả: 154 dòng, 110 dòng nằm trong hoặc sau hôm nay.
      **Vòng 5 (2026-08-08, tập trung 08/2026–12/2027):** bổ sung 26 dòng thuộc 7 nhóm sự kiện
      thường niên có nguồn: Hội sách Hà Nội; Nghinh Ông Cần Giờ; Gióng đền Sóc; Trùng Cửu và
      Miếu Bà Ngũ Hành ở Vũng Tàu; Dinh Bà Ông Lang và Lăng Ông Nam Hải ở Phú Quốc. Tổng hiện tại
      180 dòng (115 confirmed, 65 provisional), không trùng `(holiday_date,event_code)` và đúng
      scope/city. Các ngày tương lai quy đổi từ âm lịch để `provisional`, không giả định lịch dương
      chưa được công bố. Đã thêm migration sửa CHECK constraint và script import transactional
      `backend/scripts/import_holidays.py --replace`; bảng MySQL đã import đủ 180 dòng và các case
      national+city/city+NULL đều bị DB từ chối đúng thiết kế.
      **Vòng 6 (cùng ngày, theo yêu cầu "search nhiều vào" + ví dụ Concert Tổ quốc trong tim):**
      thêm 23 dòng nữa (180→203) — HCM: Concert Quốc gia "Tổ quốc trong tim" (21/8/2026, đối chiếu
      2 nguồn lệch ngày 21 vs 23/8, chọn 21/8 vì là văn bản UBND TP.HCM chính thức, nguồn 23/8 chỉ là
      trang đăng ký vé) + Heritage Festival - Ngày Di sản Văn hoá VN (23-24/11/2026, khác với "Ngày
      Văn hoá VN tại Hà Nội" đã có). Hà Nội: Festival Thăng Long - Hà Nội lần II (11-20/9/2026) + vở
      diễn Thăng Long Ngự Yến (10/10/2026). Phú Quốc: Lễ hội Đền thờ Nguyễn Trung Trực (27-29/8 âm
      lịch, tính cả 2026-2028). Đã loại: giải đua thuyền buồm VPS Cup (search ra nhầm là ở Nha Trang,
      không phải Vũng Tàu — thành phố đã bỏ khỏi scope); các gói ẩm thực riêng của 1 resort (Regent
      Phú Quốc, Ocean Club) vì là khuyến mãi 1 khách sạn, không phải tín hiệu nhu cầu toàn thành phố;
      Lễ hội Sông nước TP.HCM và Liên hoan võ thuật Vũng Tàu vẫn chỉ ghi "tháng 11" chung chung, không
      có ngày cụ thể nên chưa đưa vào. Đã chạy lại `import_holidays.py --replace` đồng bộ DB → 203 dòng.

