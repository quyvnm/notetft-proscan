# notetft-proscan

Bot quét lịch sử đấu rank của top 100 global + người chơi do Sổ Tay TFT theo dõi (nguồn: tactics.tools),
3 giờ/lần bằng GitHub Actions. Kết quả nằm ở nhánh `data`:

- `pro_matches.json.gz`: các trận + bàn cờ (giống `studio/data/pro_matches.json`)
- `pros.json`: danh sách người chơi sau khi đồng bộ top 100
- `status.json`: lần quét gần nhất (giờ UTC, số trận mới, lỗi, log)

Không sửa code ở đây bằng tay: `tools/pro_scan.py`, `run_scan.py`, workflow được admin studio đẩy lên
(`studio/tools/proscan_cloud.py`, nguồn ở `studio/cloud/proscan/`). Danh sách người chơi: `config/pros.json`
(sửa trong admin > Cài đặt, hoặc sửa thẳng file này trên GitHub).
