from backend.pii_engine import pii_engine, generate_valid_tw_id, generate_fake_phone

def test_tw_id_generation():
    fake_id = generate_valid_tw_id('A', '1')
    assert len(fake_id) == 10
    assert fake_id[0] == 'A'
    assert fake_id[1] == '1'

def test_phone_generation():
    fake_phone = generate_fake_phone("0912-345-678")
    assert fake_phone.startswith("09")
    assert "-" in fake_phone

def test_dataset_deidentification():
    raw_data = [
        {
            "姓名": "王大明",
            "身分證": "A123456789",
            "手機": "0912-345-678",
            "Email": "daming@example.com"
        }
    ]
    mock_data, mapping = pii_engine.process_dataset(raw_data)

    assert len(mock_data) == 1
    assert mock_data[0]["姓名"] != "王大明"
    assert mock_data[0]["身分證"] != "A123456789"
    assert mock_data[0]["身分證"][0] == 'A'
    assert len(mapping) >= 4

def test_passport_uses_passport_format_not_tw_id_format():
    raw_data = [{"護照號碼": "312345678"}]
    mock_data, mapping = pii_engine.process_dataset(raw_data)
    fake_passport = mock_data[0]["護照號碼"]
    assert fake_passport != "312345678"
    assert fake_passport.isdigit()
    assert len(fake_passport) == 9

def test_vehicle_plate_deidentification():
    raw_data = [{"車牌號碼": "ABC-1234"}]
    mock_data, mapping = pii_engine.process_dataset(raw_data)
    fake_plate = mock_data[0]["車牌號碼"]
    assert fake_plate != "ABC-1234"
    assert "-" in fake_plate

def test_gender_generalization():
    raw_data = [{"性別": "男"}, {"性別": "女"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["性別"] == "男"
    assert mock_data[1]["性別"] == "女"

def test_age_generalized_to_range_not_exact_value():
    raw_data = [{"年齡": "34"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["年齡"] == "30-39歲"

def test_occupation_generalized_to_broad_category():
    raw_data = [{"職業": "心臟科主治醫師"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["職業"] == "醫療"

def test_education_generalized_and_strips_school_name():
    raw_data = [{"學歷": "國立台灣大學電機所碩士"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["學歷"] == "碩士"
    assert "台灣大學" not in mock_data[0]["學歷"]

def test_marital_status_strips_spouse_name():
    raw_data = [{"婚姻狀況": "已婚，配偶為林小華"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["婚姻狀況"] == "已婚"
    assert "林小華" not in mock_data[0]["婚姻狀況"]

def test_geo_coordinate_precision_reduced():
    raw_data = [{"座標": "25.033000,121.565400"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["座標"] == "25.03, 121.57"

def test_financial_record_pseudonymized():
    raw_data = [{"信用卡卡號": "4111-1111-1111-1111"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    assert mock_data[0]["信用卡卡號"] != "4111-1111-1111-1111"

def test_sensitive_categories_are_redacted_not_fabricated():
    raw_data = [{
        "病歷": "高血壓，服用降血壓藥物",
        "犯罪前科": "無",
        "性傾向": "不願透露",
        "宗教信仰": "佛教",
        "政治立場": "無黨籍",
        "生物特徵": "指紋編號 X123",
    }]
    mock_data, mapping = pii_engine.process_dataset(raw_data)
    row = mock_data[0]
    assert row["病歷"] == "[已遮蔽敏感資料－病歷／醫療紀錄／基因健檢]"
    assert row["犯罪前科"] == "[已遮蔽敏感資料－犯罪前科]"
    assert row["性傾向"] == "[已遮蔽敏感資料－性生活紀錄]"
    assert row["宗教信仰"] == "[已遮蔽敏感資料－宗教信仰]"
    assert row["政治立場"] == "[已遮蔽敏感資料－政治立場]"
    assert row["生物特徵"] == "[已遮蔽敏感資料－相片／生物特徵]"
    # 確保敏感內容沒有被當作假名化來源殘留在對照表中
    assert "高血壓，服用降血壓藥物" not in mapping.values()

def test_process_text_detects_plate_and_geo_in_free_text():
    text = "王先生的車牌是 ABC-1234，昨天在 25.033000, 121.565400 打卡。"
    result, mapping = pii_engine.process_text(text)
    assert "ABC-1234" not in result
    assert "25.033000, 121.565400" not in result

def test_process_text_redacts_sensitive_content_in_free_text():
    """
    「備註」這類自由文字欄位沒有欄位名稱可以比對，process_dataset() 的
    SENSITIVE_CATEGORY_KEYWORDS（比對欄位名稱）完全掃不到寫在文字內容
    裡的敏感描述——這是 process_text() 這條路要另外處理的缺口。
    """
    text = "陳曉明先生最近確診糖尿病，也有輕微前科紀錄，是虔誠的佛教徒，支持民進黨。"
    result, mapping = pii_engine.process_text(text)

    # 注意：「犯罪前科」「政治立場」這些遮蔽標記本身的類別名稱字面上就會
    # 包含「前科」；真正要確認的是「原始的具體內容」不再出現，而不是
    # 類別描述詞完全消失。
    assert "糖尿病" not in result
    assert "佛教徒" not in result
    assert "支持民進黨" not in result
    assert "[已遮蔽敏感資料－病歷／醫療紀錄／基因健檢]" in result
    assert "[已遮蔽敏感資料－犯罪前科]" in result
    assert "[已遮蔽敏感資料－宗教信仰]" in result
    assert "[已遮蔽敏感資料－政治立場]" in result
    # 敏感內容不進假名化對照表（不生成看似合理的假值）
    assert "糖尿病" not in mapping.values()

def test_process_text_collapses_adjacent_duplicate_sensitive_markers():
    """「確診」+「糖尿病」都屬於病歷類別，緊鄰出現時應合併成一個遮蔽標記，
    不要重複兩次讓輸出看起來很奇怪。"""
    text = "最近確診糖尿病。"
    result, _ = pii_engine.process_text(text)
    assert result.count("已遮蔽敏感資料") == 1

def test_dataset_free_text_column_redacts_sensitive_content_via_fallback():
    """對應 process_dataset()：欄位名稱是「備註」這種一般名稱、不會被
    SENSITIVE_CATEGORY_KEYWORDS 的欄位名稱比對命中時，內容裡的敏感描述
    仍要透過 process_text() 的內容關鍵字比對被遮蔽掉。"""
    raw_data = [{"備註": "陳曉明先生最近確診糖尿病，需要長期服藥。"}]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    note = mock_data[0]["備註"]
    assert "糖尿病" not in note
    assert "[已遮蔽敏感資料－病歷／醫療紀錄／基因健檢]" in note
    assert "需要長期服藥" in note

def test_process_text_address_replaces_span_not_whole_string():
    text = "陳曉明先生上週在台北市信義路開會，緊急聯絡方式為 0912-345-678。"
    result, _ = pii_engine.process_text(text)
    assert "0912-345-678" not in result
    assert "台北市信義路" not in result
    # 姓名與句子其餘敘述應完整保留，不應被地址判斷整段吞掉
    assert "陳曉明先生上週在" in result
    assert "開會，緊急聯絡方式為" in result

def test_dataset_free_text_column_keeps_surrounding_context():
    """
    欄位名稱未命中任何已知類別關鍵字時（例如自由文字「備註」欄），
    內容中夾帶的電話/Email 等個資應被就地遮蔽，而不是把整格文字
    都替換成單一假值、連帶刪掉其餘無關文字（曾經發生的迴歸）。
    """
    raw_data = [{
        "備註": "林老師的緊急聯絡人電話是 04-23456789，Email 為 mei.lin02@example.com。"
    }]
    mock_data, _ = pii_engine.process_dataset(raw_data)
    note = mock_data[0]["備註"]
    assert "04-23456789" not in note
    assert "mei.lin02@example.com" not in note
    assert "林老師的緊急聯絡人電話是" in note
    assert "Email 為" in note
