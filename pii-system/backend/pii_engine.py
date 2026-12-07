import re
import random
import string
import math
from typing import Dict, Tuple, List, Any

# 台灣身分證字號縣市代碼對應數值 (用於 Checksum)
TW_CITY_CODE = {
    'A': 10, 'B': 11, 'C': 12, 'D': 13, 'E': 14, 'F': 15, 'G': 16, 'H': 17,
    'I': 34, 'J': 18, 'K': 19, 'L': 20, 'M': 21, 'N': 22, 'O': 35, 'P': 23,
    'Q': 24, 'R': 25, 'S': 26, 'T': 27, 'U': 28, 'V': 29, 'W': 32, 'X': 30,
    'Y': 31, 'Z': 33
}

# 台灣縣市名稱
TW_CITIES = [
    "台北市", "新北市", "桃園市", "台中市", "台南市", "高雄市",
    "基隆市", "新竹市", "嘉義市", "新竹縣", "苗栗縣", "彰化縣",
    "南投縣", "雲林縣", "嘉義縣", "屏東縣", "宜蘭縣", "花蓮縣",
    "台東縣", "澎湖縣", "金門縣", "連江縣"
]

TW_ROADS = ["中山路", "中正路", "中華路", "民生路", "和平路", "復興路", "台灣大道", "敦化南路", "南京東路", "成功路", "信義路"]

def generate_valid_tw_id(city_letter: str = 'A', gender_digit: str = '1') -> str:
    """生成合規且符合原本縣市與性別的假台灣身分證字號"""
    city_letter = city_letter.upper() if city_letter.upper() in TW_CITY_CODE else 'A'
    gender_digit = gender_digit if gender_digit in ['1', '2'] else '1'
    
    n_code = TW_CITY_CODE[city_letter]
    n1, n2 = n_code // 10, n_code % 10
    
    random_digits = [random.randint(0, 9) for _ in range(7)]
    g = int(gender_digit)
    
    total = n1*1 + n2*9 + g*8
    weights = [7, 6, 5, 4, 3, 2, 1]
    for d, w in zip(random_digits, weights):
        total += d * w
        
    check_digit = (10 - (total % 10)) % 10
    return f"{city_letter}{gender_digit}{''.join(map(str, random_digits))}{check_digit}"

def generate_fake_phone(original: str) -> str:
    """生成格式對應的假手機或市話號碼"""
    has_hyphen = '-' in original
    original_clean = re.sub(r'[^\d]', '', original)
    
    if original_clean.startswith("09") or len(original_clean) == 10:
        prefix = "09" + f"{random.randint(10, 99):02d}"
        mid = f"{random.randint(100, 999):03d}"
        tail = f"{random.randint(1000, 9999):04d}"
        return f"{prefix}-{mid}-{tail}" if has_hyphen else f"{prefix}{mid}{tail}"
    else:
        area_code = original_clean[:2] if len(original_clean) >= 2 and original_clean.startswith("0") else "02"
        num_part = f"{random.randint(20000000, 89999999)}"
        return f"{area_code}-{num_part}" if has_hyphen else f"{area_code}{num_part}"

def generate_fake_email(original: str) -> str:
    """生成格式對應的假 Email"""
    parts = original.split('@')
    user_part = "user_" + ''.join(random.choices(string.ascii_lowercase + string.digits, k=6))
    domain = parts[1] if len(parts) > 1 and '.' in parts[1] else "testmail.com"
    return f"{user_part}@{domain}"

# 常見真實姓氏與名字字庫 (用於替換)
SURNAMES = ["陳", "林", "黃", "張", "李", "王", "吳", "劉", "蔡", "楊", "許", "鄭", "謝", "郭", "洪", "曾", "廖", "賴"]
NAMES = ["家豪", "志明", "建宏", "俊傑", "冠宇", "雅婷", "春梅", "怡君", "美玲", "詩涵", "柏翰", "宗翰", "子軒", "家銘", "心怡", "淑芬"]

def generate_fake_name(original: str) -> str:
    """生成假中文姓名"""
    surname = random.choice(SURNAMES)
    name = random.choice(NAMES)
    if len(original) <= 2:
        return f"{surname}某"
    return f"{surname}{name}"

def generate_fake_address(original: str) -> str:
    """生成格式對應的假地址"""
    city = random.choice(TW_CITIES)
    road = random.choice(TW_ROADS)
    num = random.randint(1, 300)
    floor = random.randint(1, 15)
    return f"{city}{road}{num}號{floor}樓"

def generate_fake_date(original: str) -> str:
    """生成格式對應的假日期/生日"""
    orig_str = str(original).strip()
    if '-' in orig_str:
        # YYYY-MM-DD
        y = random.randint(1970, 2005)
        m = f"{random.randint(1, 12):02d}"
        d = f"{random.randint(1, 28):02d}"
        return f"{y}-{m}-{d}"
    elif len(orig_str) == 8 and orig_str.isdigit():
        # YYYYMMDD
        y = random.randint(1970, 2005)
        m = f"{random.randint(1, 12):02d}"
        d = f"{random.randint(1, 28):02d}"
        return f"{y}{m}{d}"
    return orig_str

def generate_fake_passport(original: str) -> str:
    """生成格式對應的假護照號碼（台灣護照為 9 碼純數字，與身分證字號格式不同，不應共用身分證生成邏輯）"""
    digits = re.sub(r'\D', '', str(original))
    length = len(digits) if 6 <= len(digits) <= 9 else 9
    return ''.join(str(random.randint(0, 9)) for _ in range(length))

def generate_fake_credit_card(original: str) -> str:
    """生成格式對應的假信用卡號/銀行帳號，保留原始分隔符樣式"""
    digits = re.sub(r'\D', '', str(original))
    if not digits:
        digits = "0" * 16
    fake_digits = ''.join(str(random.randint(0, 9)) for _ in range(len(digits)))
    sep = '-' if '-' in str(original) else (' ' if ' ' in str(original) else '')
    if sep:
        return sep.join(fake_digits[i:i + 4] for i in range(0, len(fake_digits), 4))
    return fake_digits

def generate_fake_plate(original: str) -> str:
    """生成格式對應的假車牌號碼（保留字母/數字先後順序樣式）"""
    letters = ''.join(random.choices(string.ascii_uppercase, k=3))
    digits = ''.join(random.choices(string.digits, k=4))
    if re.match(r'^\s*\d', str(original)):
        return f"{digits}-{letters}"
    return f"{letters}-{digits}"

def generalize_age(original: str) -> str:
    """將精確年齡泛化為 10 歲一級距，降低可識別性同時保留統計可用性"""
    match = re.search(r'\d{1,3}', str(original))
    if not match:
        return str(original)
    age = int(match.group(0))
    if age < 0 or age > 120:
        return str(original)
    lower = (age // 10) * 10
    return f"{lower}-{lower + 9}歲"

def generalize_gender(original: str) -> str:
    """將性別欄位正規化為固定類別，移除可能夾帶的其他描述文字"""
    text = str(original).strip().lower()
    if text in ("男", "男性", "male", "m", "man"):
        return "男"
    if text in ("女", "女性", "female", "f", "woman"):
        return "女"
    return "其他"

OCCUPATION_CATEGORIES = {
    "醫療": ["醫師", "護理", "醫院", "診所", "藥師", "醫療", "doctor", "nurse", "醫生"],
    "教育": ["教師", "老師", "教授", "學校", "教育", "teacher", "professor"],
    "科技": ["工程師", "軟體", "資訊", "程式", "engineer", "developer", "資工"],
    "金融": ["銀行", "金融", "會計", "財務", "投資", "finance", "accountant"],
    "公部門": ["公務員", "警察", "軍人", "公務人員", "政府", "government", "police"],
    "服務業": ["服務生", "店員", "餐飲", "零售", "銷售", "service", "sales"],
    "製造業": ["作業員", "技術員", "工廠", "製造", "factory"],
    "學生": ["學生", "研究生", "student"],
    "自由業": ["自由業", "接案", "freelance", "自營"],
}

def generalize_occupation(original: str) -> str:
    """將具體職稱泛化為概略職業類別，避免透過罕見職稱識別特定個人"""
    text = str(original).lower()
    for category, keywords in OCCUPATION_CATEGORIES.items():
        if any(kw.lower() in text for kw in keywords):
            return category
    return "其他"

EDUCATION_LEVELS = [
    ("博士", ["博士", "phd", "doctorate"]),
    ("碩士", ["碩士", "研究所", "master"]),
    ("大學", ["大學", "學士", "大專", "bachelor", "university"]),
    ("專科", ["專科", "五專", "二專", "college"]),
    ("高中／高職", ["高中", "高職", "high school"]),
    ("國中以下", ["國中", "國小", "小學"]),
]

def generalize_education(original: str) -> str:
    """將學歷欄位泛化為概略教育程度分級，移除學校名稱等額外識別資訊"""
    text = str(original).lower()
    for level, keywords in EDUCATION_LEVELS:
        if any(kw.lower() in text for kw in keywords):
            return level
    return "其他"

MARITAL_STATUSES = ["已婚", "未婚", "離婚", "喪偶", "分居"]

def generalize_marital_status(original: str) -> str:
    """僅保留婚姻狀況類別本身，移除可能夾帶的配偶姓名等額外文字"""
    text = str(original)
    for status in MARITAL_STATUSES:
        if status in text:
            return status
    return "其他"

def generalize_geo(original: str) -> str:
    """將經緯度座標精度降至小數 2 位（約 1 公里範圍），模糊化地理位置軌跡"""
    match = re.search(r'(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)', str(original))
    if not match:
        return str(original)
    lat, lng = float(match.group(1)), float(match.group(2))
    return f"{lat:.2f}, {lng:.2f}"

def redact_sensitive(category_label: str) -> str:
    """
    特種（敏感）個資一律以遮蔽標記取代，不生成虛構內容。
    病歷／前科／宗教／政治立場等資料若比照其他欄位產生「看似合理的假值」，
    等於憑空捏造一筆虛構的敏感紀錄，風險高於單純遮蔽，故此類欄位一律抑制而非置換。
    """
    return f"[已遮蔽敏感資料－{category_label}]"

# 敏感隱私內容關鍵字，用於掃描「備註」這類自由文字欄位裡夾帶的敏感描述
# （process_dataset() 的 SENSITIVE_CATEGORY_KEYWORDS 只比對欄位名稱，
# 一段話寫在「備註」欄裡完全掃不到）。這裡改成比對常見的具體病名、
# 政黨、宗教名稱，而不是「疾病」「宗教」這種容易在無關語境出現的
# 泛稱字眼，降低誤判機率。
#
# 這份清單無法窮盡所有可能的講法（疾病千百種、宗教/政黨名稱也會隨時間
# 變動），純規則比對本來就只能覆蓋常見用詞——沒被列出的講法仍會漏網，
# 真正完整、理解語境的敏感內容偵測需要 NER 或 LLM 輔助，這是已知侷限。
SENSITIVE_CONTENT_KEYWORDS = [
    ("病歷／醫療紀錄／基因健檢", [
        "高血壓", "糖尿病", "憂鬱症", "躁鬱症", "思覺失調", "精神分裂",
        "癌症", "腫瘤", "愛滋病", "HIV", "B型肝炎", "C型肝炎", "肝硬化",
        "腎衰竭", "洗腎", "中風", "心臟病", "確診", "罹患",
    ]),
    ("犯罪前科", [
        "前科", "通緝中", "假釋中", "緩刑", "被判刑", "竊盜罪", "詐欺罪",
        "傷害罪", "毒品罪", "入獄服刑", "有期徒刑",
    ]),
    ("性生活紀錄", ["同性戀", "雙性戀", "跨性別者", "性傾向", "性取向"]),
    ("宗教信仰", [
        "佛教徒", "基督徒", "天主教徒", "穆斯林", "伊斯蘭教徒", "一貫道信徒",
    ]),
    ("政治立場", [
        "國民黨籍", "民進黨籍", "民眾黨籍", "時代力量黨員",
        "支持國民黨", "支持民進黨", "支持民眾黨",
    ]),
]

class PIIEngine:
    def __init__(self):
        # 修正後的正則表達式定義
        self.patterns = {
            "tw_id": r'(?i)\b[A-Z][1289]\d{8}\b',
            "mobile": r'\b09\d{2}[-\s]?\d{3}[-\s]?\d{3}\b',
            "phone": r'\b0\d{1,2}[-\s]?\d{6,8}\b',
            "email": r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}',
            "credit_card": r'\b(?:\d[ -]*?){13,16}\b',
            "ip_address": r'\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b',
            # 車牌（新式 3 碼英文+4 碼數字，或反序）與 GPS 經緯度座標，用於涵蓋間接識別資料
            "vehicle_plate": r'(?i)\b(?:[A-Z]{2,3}-\d{3,4}|\d{3,4}-[A-Z]{2,3})\b',
            "gps_coord": r'-?\d{1,3}\.\d{4,8}\s*,\s*-?\d{1,3}\.\d{4,8}',
        }
        # 地址片段（縣市＋路街段巷弄＋門牌樓層），僅擷取地址本身以便置換，
        # 避免像舊版邏輯一樣把整段文字（含其他已識別/未識別內容）都吞掉
        _city_alt = '|'.join(re.escape(c) for c in TW_CITIES)
        self.address_pattern = re.compile(
            rf'(?:{_city_alt})[一-鿿A-Za-z0-9]{{0,15}}?(?:路|街|大道|巷|弄)'
            rf'(?:[一-鿿A-Za-z0-9]{{0,10}}號)?(?:\d{{0,4}}樓)?'
        )

    def process_text(self, text: str, mapping_dict: Dict[str, str] = None) -> Tuple[str, Dict[str, str]]:
        """
        對文字內容進行深度 PII 去識別化，並維持相同 PII 映射至同一假資料
        """
        if mapping_dict is None:
            mapping_dict = {}

        if not text or not isinstance(text, str):
            return text, mapping_dict

        result_text = text

        # 0. 敏感隱私內容關鍵字比對與遮蔽（例如「備註」欄裡寫「上週因高血壓
        #    住院」）。優先於其他步驟處理，避免遮蔽標記被後續格式保留式的
        #    假資料生成邏輯誤判成一般文字內容。
        for label, keywords in SENSITIVE_CONTENT_KEYWORDS:
            for kw in keywords:
                if kw in result_text:
                    if kw not in mapping_dict:
                        mapping_dict[kw] = redact_sensitive(label)
                    result_text = result_text.replace(kw, mapping_dict[kw])
        # 同一段文字裡臨近的敏感關鍵字（例如「確診」+「糖尿病」都屬於病歷
        # 類別）各自獨立比對，可能會產生兩個緊鄰的相同遮蔽標記——合併成
        # 一個，不影響遮蔽效果，只是讓輸出更好讀。
        result_text = re.sub(r'(\[已遮蔽敏感資料－[^\]]+\])\1+', r'\1', result_text)

        # 1. 台灣身分證字號比對與替換
        tw_ids = re.findall(self.patterns["tw_id"], result_text)
        for item in set(tw_ids):
            if item not in mapping_dict:
                city = item[0].upper()
                gender = item[1]
                mapping_dict[item] = generate_valid_tw_id(city, gender)
            result_text = result_text.replace(item, mapping_dict[item])

        # 2. 手機號碼比對與替換
        mobiles = re.findall(self.patterns["mobile"], result_text)
        for item in set(mobiles):
            if item not in mapping_dict:
                mapping_dict[item] = generate_fake_phone(item)
            result_text = result_text.replace(item, mapping_dict[item])

        # 3. 市話號碼比對與替換
        phones = re.findall(self.patterns["phone"], result_text)
        for item in set(phones):
            if item not in mapping_dict and item not in mobiles:
                mapping_dict[item] = generate_fake_phone(item)
            result_text = result_text.replace(item, mapping_dict.get(item, item))

        # 4. Email 比對與替換
        emails = re.findall(self.patterns["email"], result_text)
        for item in set(emails):
            if item not in mapping_dict:
                mapping_dict[item] = generate_fake_email(item)
            result_text = result_text.replace(item, mapping_dict[item])

        # 5. IP 位址比對與替換
        ips = re.findall(self.patterns["ip_address"], result_text)
        for item in set(ips):
            if item not in mapping_dict:
                fake_ip = f"192.168.{random.randint(1,254)}.{random.randint(1,254)}"
                mapping_dict[item] = fake_ip
            result_text = result_text.replace(item, mapping_dict[item])

        # 6. 信用卡/銀行帳號比對與替換（財務紀錄）
        credit_cards = re.findall(self.patterns["credit_card"], result_text)
        for item in set(credit_cards):
            if item not in mapping_dict:
                mapping_dict[item] = generate_fake_credit_card(item)
            result_text = result_text.replace(item, mapping_dict[item])

        # 7. 車牌號碼比對與替換
        plates = re.findall(self.patterns["vehicle_plate"], result_text)
        for item in set(plates):
            if item not in mapping_dict:
                mapping_dict[item] = generate_fake_plate(item)
            result_text = result_text.replace(item, mapping_dict[item])

        # 8. GPS 經緯度座標比對與泛化（地理位置軌跡，降低精度而非完全替換）
        gps_coords = re.findall(self.patterns["gps_coord"], result_text)
        for item in set(gps_coords):
            if item not in mapping_dict:
                mapping_dict[item] = generalize_geo(item)
            result_text = result_text.replace(item, mapping_dict[item])

        # 9. 地址特徵比對與替換（僅替換命中的地址片段本身，保留其餘文字脈絡）
        addresses = self.address_pattern.findall(result_text)
        for item in set(addresses):
            if item not in mapping_dict:
                mapping_dict[item] = generate_fake_address(item)
            result_text = result_text.replace(item, mapping_dict[item])

        return result_text, mapping_dict

    def process_dataset(self, rows: List[Any]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        """
        對結構化數據進行全面的敏感欄位特徵識別與去識別化。

        依「個人資料保護法」的三層分類分別採不同處理策略：
        - 直接識別資料（姓名/身分證/護照/電話/地址/Email/車牌/財務帳號）：
          置換為格式相符的假資料（假名化），維持可分析的資料格式。
        - 間接識別資料（性別/年齡/職業/教育/婚姻家庭/地理位置）：
          泛化為較粗粒度的類別或範圍，降低可識別性但保留統計可用性。
        - 敏感隱私資料（病歷醫療/基因健檢/犯罪前科/性生活/宗教信仰/政治立場/
          相片生物特徵）：一律遮蔽抑制，不生成看似合理的假內容，避免捏造出
          虛構但足以誤導的敏感紀錄。
        """
        mapping_dict = {}
        processed_rows = []

        # ---- 直接識別資料 ----
        NAME_KEYWORDS = ["姓名", "名字", "人名", "聯絡人", "主管", "員工", "負責人", "使用者", "name", "full_name", "fname", "lname", "contact", "employee", "user", "owner", "person", "manager", "author", "client", "customer"]
        ID_KEYWORDS = ["身分證", "身份證", "證號", "統編", "居留證", "id", "id_card", "id_number", "id_no", "twid", "ssn", "national_id", "tax_id", "identity"]
        PASSPORT_KEYWORDS = ["護照", "passport"]
        PHONE_KEYWORDS = ["電話", "手機", "行動", "市話", "傳真", "聯絡電話", "phone", "mobile", "tel", "telephone", "fax", "contact_no", "cell", "mobile_no", "phone_no"]
        EMAIL_KEYWORDS = ["信箱", "電子郵件", "郵件", "email", "mail", "e-mail", "email_addr", "mail_address"]
        ADDRESS_KEYWORDS = ["地址", "住址", "通訊處", "戶籍", "縣市", "address", "addr", "location", "city", "residence", "street"]
        PLATE_KEYWORDS = ["車牌", "牌照", "license_plate", "plate_no", "vehicle_no", "car_plate"]
        FINANCIAL_KEYWORDS = ["信用卡", "卡號", "銀行帳戶", "銀行帳號", "帳號", "存款", "account_no", "bank_account", "credit_card", "card_no"]
        DATE_KEYWORDS = ["生日", "出生", "到職", "入職", "日期", "dob", "birth", "date", "birthday", "hire_date"]

        # ---- 間接識別資料 ----
        GENDER_KEYWORDS = ["性別", "gender", "sex"]
        AGE_KEYWORDS = ["年齡", "歲數", "age"]
        OCCUPATION_KEYWORDS = ["職業", "職稱", "job_title", "occupation", "profession", "job"]
        EDUCATION_KEYWORDS = ["學歷", "教育程度", "education", "degree", "academic"]
        MARITAL_KEYWORDS = ["婚姻", "家庭狀況", "marital", "family_status", "marriage"]
        GEO_KEYWORDS = ["座標", "經緯度", "gps", "location_track", "軌跡", "打卡地點", "足跡", "latitude", "longitude", "geo_location"]

        # ---- 敏感隱私資料（一律遮蔽，不做假名化） ----
        SENSITIVE_CATEGORY_KEYWORDS = [
            ("病歷／醫療紀錄／基因健檢", ["病歷", "診斷", "醫療紀錄", "病史", "用藥", "處方", "健檢", "體檢", "基因", "血型", "疾病", "medical", "diagnosis", "prescription", "health_check", "dna", "genetic"]),
            ("犯罪前科", ["前科", "犯罪紀錄", "刑案", "判決", "起訴", "犯罪", "criminal", "conviction", "offense"]),
            ("性生活紀錄", ["性生活", "性傾向", "性取向", "sexual_orientation", "sex_life"]),
            ("宗教信仰", ["宗教", "信仰", "religion", "faith"]),
            ("政治立場", ["政黨", "政治立場", "政治傾向", "political", "party_affiliation"]),
            ("相片／生物特徵", ["相片", "照片", "大頭照", "生物特徵", "指紋", "臉部辨識", "photo", "image", "face_id", "fingerprint", "biometric", "avatar"]),
        ]

        for row in rows:
            if not isinstance(row, dict):
                row = {"content": str(row)}

            new_row = {}
            for col_name, val in row.items():
                if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
                    val = None

                val_str = str(val).strip() if val is not None else ""
                col_lower = str(col_name).lower()

                if not val_str:
                    new_row[col_name] = val
                    continue

                # 0. 敏感隱私資料最優先判斷：一律遮蔽，不進入後續假名化/泛化分支
                sensitive_label = None
                for label, keywords in SENSITIVE_CATEGORY_KEYWORDS:
                    if any(kw in col_lower for kw in keywords):
                        sensitive_label = label
                        break

                if sensitive_label:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = redact_sensitive(sensitive_label)
                    new_row[col_name] = mapping_dict[val_str]
                    continue

                # 1. 欄位名稱屬性判斷
                is_name_col = any(kw in col_lower for kw in NAME_KEYWORDS)
                is_id_col = any(kw in col_lower for kw in ID_KEYWORDS)
                is_passport_col = any(kw in col_lower for kw in PASSPORT_KEYWORDS)
                is_phone_col = any(kw in col_lower for kw in PHONE_KEYWORDS)
                is_email_col = any(kw in col_lower for kw in EMAIL_KEYWORDS)
                is_addr_col = any(kw in col_lower for kw in ADDRESS_KEYWORDS)
                is_plate_col = any(kw in col_lower for kw in PLATE_KEYWORDS)
                is_financial_col = any(kw in col_lower for kw in FINANCIAL_KEYWORDS)
                is_date_col = any(kw in col_lower for kw in DATE_KEYWORDS)
                is_gender_col = any(kw in col_lower for kw in GENDER_KEYWORDS)
                is_age_col = any(kw in col_lower for kw in AGE_KEYWORDS)
                is_occupation_col = any(kw in col_lower for kw in OCCUPATION_KEYWORDS)
                is_education_col = any(kw in col_lower for kw in EDUCATION_KEYWORDS)
                is_marital_col = any(kw in col_lower for kw in MARITAL_KEYWORDS)
                is_geo_col = any(kw in col_lower for kw in GEO_KEYWORDS)

                # 2. 欄位名稱已明確標示類型時，內容正則僅用來輔助決定假資料格式
                #    （例如身分證欄位的縣市/性別碼），不再單獨作為「整格替換」的觸發條件。
                #    未命名為特定類型的欄位一律交給 process_text 逐段掃描替換，
                #    避免把自由文字整格吞掉、誤刪同一格內其他未命中的文字內容。
                tw_id_match = re.search(r'(?i)\b[A-Z][1289]\d{8}\b', val_str)

                # 3. 去識別化處理分支 (依照特徵優先序)
                if is_id_col:
                    if val_str not in mapping_dict:
                        m = tw_id_match.group(0) if tw_id_match else val_str
                        city = m[0].upper() if len(m) > 0 and m[0].isalpha() else 'A'
                        gender = m[1] if len(m) > 1 and m[1] in ['1','2'] else '1'
                        mapping_dict[val_str] = generate_valid_tw_id(city, gender)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_passport_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_passport(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_plate_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_plate(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_email_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_email(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_phone_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_phone(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_financial_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_credit_card(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_geo_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generalize_geo(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_addr_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_address(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_name_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_name(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_gender_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generalize_gender(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_age_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generalize_age(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_occupation_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generalize_occupation(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_education_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generalize_education(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_marital_col:
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generalize_marital_status(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                elif is_date_col or (len(val_str) == 8 and val_str.isdigit() and (val_str.startswith("19") or val_str.startswith("20"))):
                    if val_str not in mapping_dict:
                        mapping_dict[val_str] = generate_fake_date(val_str)
                    new_row[col_name] = mapping_dict[val_str]

                else:
                    # 4. 通用文本正則掃描
                    cleaned_val, mapping_dict = self.process_text(val_str, mapping_dict)
                    new_row[col_name] = cleaned_val

            processed_rows.append(new_row)

        return processed_rows, mapping_dict

pii_engine = PIIEngine()
