import sqlite3
import datetime
import os
import sys
import difflib
import unicodedata
from datetime import timedelta

# ==========================================
# 0. 定数・ユーティリティ
# ==========================================
DB_NAME = "VitalLedger.sqlite3"
SQL_FILE = "init_table.sql"          # テーブル定義
SAMPLE_SQL_FILE = "init_setup_sample.sql"  # 初期設定サンプルデータ

def datetime_to_serial(dt):
	"""PythonのdatetimeをExcelシリアル値(REAL)に変換"""
	if dt is None: return None
	delta = dt - datetime.datetime(1899, 12, 30)
	return float(delta.days) + (float(delta.seconds) / 86400)

def serial_to_datetime(serial):
	"""Excelシリアル値をPythonのdatetimeに変換"""
	if serial is None: return None
	base = datetime.datetime(1899, 12, 30)
	delta = timedelta(days=serial)
	return base + delta

def format_serial(serial, fmt="%Y/%m/%d %H:%M"):
	"""シリアル値を読みやすい文字列に"""
	if serial is None: return "---"
	dt = serial_to_datetime(serial)
	return dt.strftime(fmt)

def parse_date_input(val_str):
	"""8桁の数字(YYYYMMDD)をシリアル値に変換"""
	if not val_str: return None
	if len(val_str) == 8 and val_str.isdigit():
		try:
			y = int(val_str[0:4])
			m = int(val_str[4:6])
			d = int(val_str[6:8])
			dt = datetime.datetime(y, m, d)
			return datetime_to_serial(dt)
		except ValueError:
			return None
	return None

def get_month_range(yyyymm_str):
	"""YYYYMM文字列から、その月の開始と終了のシリアル値を返す"""
	if len(yyyymm_str) != 6 or not yyyymm_str.isdigit():
		return None, None
	try:
		y = int(yyyymm_str[0:4])
		m = int(yyyymm_str[4:6])
		start_dt = datetime.datetime(y, m, 1)
		if m == 12:
			next_month = datetime.datetime(y + 1, 1, 1)
		else:
			next_month = datetime.datetime(y, m + 1, 1)
		end_dt = next_month - timedelta(seconds=1)
		return datetime_to_serial(start_dt), datetime_to_serial(end_dt)
	except:
		return None, None

def get_str_width(text):
	"""文字列の表示幅を計算（半角=1, 全角=2）"""
	width = 0
	for c in str(text):
		if unicodedata.east_asian_width(c) in 'FWA':
			width += 2
		else:
			width += 1
	return width

def pad_str(text, width, align='left', fillchar=' '):
	"""指定された表示幅になるようにパディングする"""
	text = str(text) if text is not None else ""
	w = get_str_width(text)
	if w >= width:
		return text

	pad_len = width - w
	padding = fillchar * pad_len

	if align == 'right':
		return padding + text
	elif align == 'center':
		left_pad = fillchar * (pad_len // 2)
		right_pad = fillchar * (pad_len - len(left_pad))
		return left_pad + text + right_pad
	else: # left
		return text + padding

def get_input(prompt, required=True, cast_func=None):
	"""入力補助関数"""
	while True:
		val = input(prompt + ": ").strip()
		if not val:
			if required:
				print("入力が必要です。")
				continue
			else:
				return None
		if cast_func:
			try:
				return cast_func(val)
			except:
				print("形式が正しくありません。")
				continue
		return val

table_map = {
	'UNIVERSAL': 'm_foods_universal',
	'MEASURED': 'm_foods_measured',
	'PROCESSED': 'm_foods_processed',
	'OUT_EAT': 'm_foods_processed' # 外食は加工食品DBを利用
}

# 栄養素・味覚のカラム定義 (スキーマの全キー)
NUTRIENT_COLUMNS = [
	('energy_kcal', "エネルギーkcal"), ('protein_g', "タンパク質g"),
	('fat_g', "脂質g"), ('carb_g', "炭水化物g"), ('salt_equiv_g', "食塩相当量g")
]
TASTE_COLUMNS = [
	('taste_sweet', "甘味"), ('taste_salty', "塩味"), ('taste_sour', "酸味"),
	('taste_bitter', "苦味"), ('taste_umami', "旨味"), ('taste_pungent', "辛味"),
	('taste_cooling', "清涼感"), ('taste_astringency', "渋味"),
	('taste_richness', "コク"), ('taste_sharpness', "キレ")
]

def ask_yes_no(prompt, default=False):
	"""y/n入力ヘルパー (空入力時はdefault)"""
	ans = get_input(prompt, required=False, cast_func=str)
	if ans is None: return default
	ans = ans.lower()
	if ans in ('y', 'yes'): return True
	if ans in ('n', 'no'): return False
	return default

def print_header(cols):
	"""cols = [(text, width, align), ...] のヘッダ行と区切り行を出力"""
	line_parts = []
	div_parts = []
	for text, w, align in cols:
		line_parts.append(pad_str(text, w, align))
		div_parts.append("-" * w)
	print(" | ".join(line_parts))
	print("-+-".join(div_parts))

def print_row(cols):
	"""cols = [(text, width, align), ...] の1行を出力"""
	line_parts = []
	for text, w, align in cols:
		line_parts.append(pad_str(text, w, align))
	print(" | ".join(line_parts))

# ==========================================
# 導出関数 (保存せず計算で求める値の算出ロジック)
# ==========================================

def month_shift(y, m, k):
	"""年月をkヶ月ずらす"""
	idx = y * 12 + (m - 1) + k
	return idx // 12, idx % 12 + 1

def month_day_clamped(y, m, d):
	"""その月の日付 (月末を超える場合は月末にクランプ)"""
	if m == 12: ny, nm = y + 1, 1
	else: ny, nm = y, m + 1
	last_day = (datetime.datetime(ny, nm, 1) - timedelta(days=1)).day
	return datetime.datetime(y, m, min(d, last_day))

def get_rule_period(ptype, start_day, ref_serial):
	"""
	還元ルールの集計期間 (start_serial, end_serial) を返す。
	MONTHLY: period_start_day日〜翌月同日-1秒 (NULL/1は暦通り)
	YEARLY: period_start_dayを3月1日からの累計日数として解釈 (NULLは暦年)
	"""
	ref = serial_to_datetime(ref_serial)

	def bounds(s_dt, nxt_dt):
		return datetime_to_serial(s_dt), datetime_to_serial(nxt_dt - timedelta(seconds=1))

	if ptype == 'YEARLY':
		if not start_day or start_day < 1:
			return bounds(datetime.datetime(ref.year, 1, 1), datetime.datetime(ref.year + 1, 1, 1))
		for k in (0, -1):
			s = datetime.datetime(ref.year + k, 3, 1) + timedelta(days=start_day - 1)
			if s <= ref:
				nxt = datetime.datetime(ref.year + k + 1, 3, 1) + timedelta(days=start_day - 1)
				return bounds(s, nxt)
		s = datetime.datetime(ref.year - 1, 3, 1) + timedelta(days=start_day - 1)
		nxt = datetime.datetime(ref.year, 3, 1) + timedelta(days=start_day - 1)
		return bounds(s, nxt)

	# MONTHLY
	if not start_day or start_day < 2:
		ny, nm = month_shift(ref.year, ref.month, 1)
		return bounds(datetime.datetime(ref.year, ref.month, 1), datetime.datetime(ny, nm, 1))
	for k in (0, -1):
		y, m = month_shift(ref.year, ref.month, k)
		s = month_day_clamped(y, m, start_day)
		if s <= ref:
			ny, nm = month_shift(y, m, 1)
			nxt = month_day_clamped(ny, nm, start_day)
			return bounds(s, nxt)
	y, m = month_shift(ref.year, ref.month, -1)
	s = month_day_clamped(y, m, start_day)
	ny, nm = month_shift(y, m, 1)
	nxt = month_day_clamped(ny, nm, start_day)
	return bounds(s, nxt)

# ==========================================
# 1. データベース管理クラス
# ==========================================
class Database:
	def __init__(self):
		self.conn = None
		self.cursor = None
		self.connect()

	def connect(self):
		needs_init = not os.path.exists(DB_NAME)
		self.conn = sqlite3.connect(DB_NAME)
		self.conn.row_factory = sqlite3.Row
		self.cursor = self.conn.cursor()
		self.cursor.execute("PRAGMA foreign_keys = ON;")
		if needs_init: self.init_db_from_file()
		self.ensure_snapshot_tables()

	def init_db_from_file(self):
		if not os.path.exists(SQL_FILE):
			print(f"[Error] {SQL_FILE} が見つかりません。")
			sys.exit(1)
		try:
			# 1. テーブル定義 (init_table.sql)
			with open(SQL_FILE, 'r', encoding='utf-8') as f:
				self.cursor.executescript(f.read())
			self.conn.commit()
			print(f"DB初期化完了 ({SQL_FILE})。")

			# 2. 初期設定サンプルデータ (init_setup_sample.sql)
			if os.path.exists(SAMPLE_SQL_FILE):
				if ask_yes_no("サンプルデータ(init_setup_sample.sql)を読み込みますか？ (y/N)"):
					self.load_sample_data()
		except Exception as e:
			print(f"DB初期化エラー: {e}")
			sys.exit(1)

	def load_sample_data(self):
		"""init_setup_sample.sql の初期設定データを読み込む (失敗時は全て取り消す)"""
		if not os.path.exists(SAMPLE_SQL_FILE):
			print(f"[Error] {SAMPLE_SQL_FILE} が見つかりません。")
			return
		try:
			with open(SAMPLE_SQL_FILE, 'r', encoding='utf-8') as f:
				script = f.read()
			# BEGIN〜COMMITで括り、途中の制約違反時は部分的な投入を防ぐ
			self.cursor.executescript("BEGIN;\n" + script + "\nCOMMIT;")
			print("サンプルデータの読み込み完了。")
		except Exception as e:
			print(f"サンプルデータ読み込みエラー (重複等): {e}")
			try:
				self.conn.rollback()
				print("サンプルデータの投入を取り消しました (全て未適用)。")
			except Exception:
				pass

	def ensure_snapshot_tables(self):
		"""旧DBのマイグレーション + インデックス/トリガーの保証"""
		self._ensure_wallet_balances()
		self._ensure_indexes()
		self._ensure_triggers()

	def _table_columns(self, table):
		cur = self.conn.cursor()
		cur.execute(f"PRAGMA table_info({table})")
		return [info[1] for info in cur.fetchall()]

	def _ensure_wallet_balances(self):
		try:
			# init_table.sql の定義と同一スキーマ
			self.cursor.execute("""
				CREATE TABLE IF NOT EXISTS t_wallet_balances (
					id INTEGER PRIMARY KEY AUTOINCREMENT,
					wallet_id INTEGER NOT NULL,
					origin_payment_id INTEGER,
					current_amount INTEGER NOT NULL DEFAULT 0,
					updated_at REAL NOT NULL,
					FOREIGN KEY (wallet_id) REFERENCES m_wallets(id),
					FOREIGN KEY (origin_payment_id) REFERENCES t_payments(id)
				)
			""")
			self.conn.commit()

			# --- 旧残高スナップショットの移行 (Migration) ---
			cur = self.conn.cursor()
			cols = self._table_columns("t_wallet_balances")
			if cols and ('origin_payment_id' not in cols or 'id' not in cols):
				# 再構築中は外部キー検証を一時無効化
				cur.execute("PRAGMA foreign_keys = OFF")
				if 'origin_payment_id' not in cols:
					print("DB Update: t_wallet_balances に origin_payment_id を追加します")
					cur.execute("ALTER TABLE t_wallet_balances ADD COLUMN origin_payment_id INTEGER")
				if 'id' not in cols:
					print("DB Update: t_wallet_balances を新スキーマへ再構築します")
					cur.execute("""
						CREATE TABLE t_wallet_balances_new (
							id INTEGER PRIMARY KEY AUTOINCREMENT,
							wallet_id INTEGER NOT NULL,
							origin_payment_id INTEGER,
							current_amount INTEGER NOT NULL DEFAULT 0,
							updated_at REAL NOT NULL,
							FOREIGN KEY (wallet_id) REFERENCES m_wallets(id),
							FOREIGN KEY (origin_payment_id) REFERENCES t_payments(id)
						)
					""")
					cur.execute("""
						INSERT INTO t_wallet_balances_new (wallet_id, origin_payment_id, current_amount, updated_at)
						SELECT wallet_id, origin_payment_id, current_amount, COALESCE(updated_at, 0) FROM t_wallet_balances
					""")
					cur.execute("DROP TABLE t_wallet_balances")
					cur.execute("ALTER TABLE t_wallet_balances_new RENAME TO t_wallet_balances")
				cur.execute("PRAGMA foreign_keys = ON")
				self.conn.commit()
		except Exception as e:
			print(f"マイグレーション警告 (t_wallet_balances): {e}")

	def _ensure_indexes(self):
		try:
			cur = self.conn.cursor()
			# init_table.sql のインデックス定義と同一 (旧DBにも適用)
			for sql in [
				"CREATE INDEX IF NOT EXISTS idx_transactions_at       ON t_transactions(transaction_at)",
				"CREATE INDEX IF NOT EXISTS idx_details_transaction   ON t_transaction_details(transaction_id)",
				"CREATE INDEX IF NOT EXISTS idx_details_food          ON t_transaction_details(food_type, food_id)",
				"CREATE INDEX IF NOT EXISTS idx_images_transaction    ON t_transaction_images(transaction_id)",
				"CREATE INDEX IF NOT EXISTS idx_payments_transaction  ON t_payments(transaction_id)",
				"CREATE INDEX IF NOT EXISTS idx_payments_wallet       ON t_payments(wallet_id)",
				"CREATE INDEX IF NOT EXISTS idx_rates_currency        ON t_currency_rates(currency_id, effective_at)",
				"CREATE INDEX IF NOT EXISTS idx_wallets_currency      ON m_wallets(currency_id)",
				"CREATE INDEX IF NOT EXISTS idx_branches_brand        ON m_store_branches(brand_id)",
				"CREATE INDEX IF NOT EXISTS idx_inventory_detail      ON t_inventory(detail_id)",
				"CREATE INDEX IF NOT EXISTS idx_meal_details_meal     ON t_meal_details(meal_id)",
				"CREATE INDEX IF NOT EXISTS idx_meal_details_detail   ON t_meal_details(detail_id)",
				"CREATE INDEX IF NOT EXISTS idx_meal_details_inventory ON t_meal_details(inventory_id)",
				"CREATE INDEX IF NOT EXISTS idx_reward_logs_payment   ON t_reward_logs(payment_id)",
				"CREATE INDEX IF NOT EXISTS idx_reward_logs_rule      ON t_reward_logs(rule_id)",
				"CREATE INDEX IF NOT EXISTS idx_reward_sources_wallet ON m_reward_source_wallets(source_wallet_id)",
				# 一意制約 (同一起源の残高・同一行使ログの重複を禁止)
				"CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_balances_normal ON t_wallet_balances(wallet_id) WHERE origin_payment_id IS NULL",
				"CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_balances_origin ON t_wallet_balances(wallet_id, origin_payment_id) WHERE origin_payment_id IS NOT NULL",
				"CREATE UNIQUE INDEX IF NOT EXISTS uq_reward_logs_payment_rule ON t_reward_logs(payment_id, rule_id)",
			]:
				try:
					cur.execute(sql)
				except sqlite3.DatabaseError as e:
					# 旧データに重複がある場合は一意インデックス作成に失敗しうる
					print(f"インデックス警告: {e}")
			self.conn.commit()
		except Exception as e:
			print(f"マイグレーション警告 (インデックス): {e}")

	def _ensure_triggers(self):
		try:
			cur = self.conn.cursor()
			# food_type と food_id の整合 (ポリモーフィック外部キーの強制)
			#   1. 食品系なら food_id 必須、NONE/ADJUSTMENT/NULL なら禁止
			#   2. 参照先テーブル (UNIVERSAL→m_foods_universal / MEASURED→m_foods_measured
			#      / PROCESSED・OUT_EAT→m_foods_processed) に food_id が実在すること
			when_clause = """
				WHEN (NEW.food_type IN ('UNIVERSAL','MEASURED','PROCESSED','OUT_EAT') AND NEW.food_id IS NULL)
					OR (NEW.food_type IS NULL AND NEW.food_id IS NOT NULL)
					OR (NEW.food_type IN ('NONE','ADJUSTMENT') AND NEW.food_id IS NOT NULL)
					OR (NEW.food_type = 'UNIVERSAL' AND NOT EXISTS (SELECT 1 FROM m_foods_universal WHERE id = NEW.food_id))
					OR (NEW.food_type = 'MEASURED' AND NOT EXISTS (SELECT 1 FROM m_foods_measured WHERE id = NEW.food_id))
					OR (NEW.food_type IN ('PROCESSED','OUT_EAT') AND NOT EXISTS (SELECT 1 FROM m_foods_processed WHERE id = NEW.food_id))
			"""
			for name, event in [("trg_details_food_link_ins", "INSERT"), ("trg_details_food_link_upd", "UPDATE")]:
				# 旧定義が残らないよう DROP 後に作り直す (定義更新への追従)
				cur.execute(f"DROP TRIGGER IF EXISTS {name}")
				cur.execute(f"""
					CREATE TRIGGER {name}
					BEFORE {event} ON t_transaction_details
					FOR EACH ROW
					{when_clause}
					BEGIN
						SELECT RAISE(ABORT, 'food_typeとfood_idの組み合わせが不正、またはfood_idが存在しません');
					END;
				""")
			self.conn.commit()
		except Exception as e:
			print(f"マイグレーション警告 (トリガー): {e}")

	def close(self):
		if self.conn: self.conn.close()

# ==========================================
# 2. マスタ登録マネージャ
# ==========================================
class MasterManager:
	def __init__(self, db: Database):
		self.db = db

	def find_items_fuzzy(self, name):
		cur = self.db.cursor
		masters = [
			('m_foods_universal', 'UNIVERSAL'),
			('m_foods_measured', 'MEASURED'),
			('m_foods_processed', 'PROCESSED')
		]

		# 完全一致
		for table, f_type in masters:
			cur.execute(f"SELECT id, name FROM {table} WHERE name = ?", (name,))
			res = cur.fetchone()
			if res:
				return {'exact': {'id': res['id'], 'name': res['name'], 'type': f_type}, 'candidates': []}

		# あいまい検索
		candidates = []
		for table, f_type in masters:
			cur.execute(f"SELECT id, name FROM {table}")
			rows = cur.fetchall()
			names = [r['name'] for r in rows]
			matches = difflib.get_close_matches(name, names, n=3, cutoff=0.4)
			for m in matches:
				for r in rows:
					if r['name'] == m:
						candidates.append({'id': r['id'], 'name': r['name'], 'type': f_type})
						break
		return {'exact': None, 'candidates': candidates}

	def find_food_master_fuzzy(self, search_name):
		"""食品DB(3つのテーブル)からあいまい検索を行う"""
		cur = self.db.cursor
		tables = [
			('m_foods_universal', 'UNIVERSAL'),
			('m_foods_measured', 'MEASURED'),
			('m_foods_processed', 'PROCESSED')
		]
		candidates = []
		for table, f_type in tables:
			cur.execute(f"SELECT id, name FROM {table}")
			rows = cur.fetchall()
			names = [r['name'] for r in rows]
			matches = difflib.get_close_matches(search_name, names, n=3, cutoff=0.4)
			for m in matches:
				for r in rows:
					if r['name'] == m:
						candidates.append({'id': r['id'], 'name': r['name'], 'type': f_type})
						break
		return candidates

	def find_food_master_fuzzy_strict(self, search_name, food_type):
		"""指定された food_type に対応するテーブルのみを検索"""
		cur = self.db.cursor
		table = table_map.get(food_type)
		if not table: return []

		cur.execute(f"SELECT id, name FROM {table}")
		rows = cur.fetchall()
		names = [r['name'] for r in rows]
		matches = difflib.get_close_matches(search_name, names, n=3, cutoff=0.4)

		return [{'id': r['id'], 'name': r['name'], 'type': food_type}
			for r in rows if r['name'] in matches]

	def register_new_food(self, food_name, food_type):
		"""指定された food_type のテーブルにのみ登録"""
		table = table_map.get(food_type)
		cur = self.db.cursor
		cur.execute(f"INSERT INTO {table} (name) VALUES (?)", (food_name,))
		self.db.conn.commit()
		return cur.lastrowid

	def register_new_food_with_input(self, search_query, food_type):
		"""
		ユーザーにマスタ用の名前を入力させ、重複がなければ register_new_food を呼び出す。
		"""
		print(f"\n--- 食品マスタ新規登録 [{food_type}] ---")
		# 1. マスタ名の入力（search_query をデフォルト値とする）
		prompt = f"マスタに登録する食品名を入力してください [デフォルト: {search_query}]: "
		master_name = input(prompt).strip()
		if not master_name:
			master_name = search_query

		# 2. データベースを直接検索して重複チェック
		table = table_map.get(food_type)
		cur = self.db.cursor
		cur.execute(f"SELECT id FROM {table} WHERE name = ?", (master_name,))
		if cur.fetchone():
			print(f"エラー: 「{master_name}」は既に {table} に存在します。")
			return None

		# 3. 登録メソッドを呼び出す
		return self.register_new_food(master_name, food_type)

	def get_wallets_with_currency(self):
		"""
		全ての財布を通貨名(currency_name)と単位(display_unit)付きで取得する
		"""
		cur = self.db.cursor
		sql = """
			SELECT
				w.id,
				w.name,                     -- 財布の名前
				c.name AS currency_name,    -- 通貨の名前（日本円、dポイント等）を別名で取得
				c.display_unit              -- 通貨の単位（円、pt等）
			FROM m_wallets w
			JOIN m_currencies c ON w.currency_id = c.id
			ORDER BY w.id ASC
		"""
		cur.execute(sql)
		return cur.fetchall()

	# ==========================================
	# マスタ管理 (SQLファイル群の全キーを網羅する登録/一覧機能)
	# ==========================================

	def _select_currency(self, prompt, required=True):
		"""通貨を選択させてIDを返す (required=Falseなら空入力でNULL)"""
		cur = self.db.cursor
		cur.execute("SELECT id, code, name FROM m_currencies ORDER BY id")
		rows = cur.fetchall()
		for r in rows:
			print(f"  {r['id']}: {r['name']} ({r['code']})")
		suffix = " (ID, Enter=NULL)" if not required else " (ID)"
		while True:
			sel = get_input(prompt + suffix, required=required)
			if sel is None: return None
			if sel.isdigit() and any(int(sel) == r['id'] for r in rows):
				return int(sel)
			print("無効なIDです。")

	def _select_wallet(self, prompt, required=True):
		"""財布を選択させてIDを返す (required=Falseなら空入力でNULL)"""
		wallets = self.get_wallets_with_currency()
		for i, w in enumerate(wallets):
			print(f"  {i+1}: {w['name']} ({w['currency_name']})")
		suffix = " (番号, Enter=NULL)" if not required else " (番号)"
		while True:
			sel = get_input(prompt + suffix, required=required)
			if sel is None: return None
			if sel.isdigit() and 1 <= int(sel) <= len(wallets):
				return wallets[int(sel) - 1]['id']
			print("無効な番号です。")

	# --- I. 通貨・財布マスタ (m_currencies / t_currency_rates / m_wallets) ---

	def register_currency(self):
		"""m_currencies の全キー (code, name, display_unit, start_at, end_at, successor_id) を登録"""
		print("\n=== 通貨登録 (m_currencies) ===")
		code = get_input("コード (例: JPY, R_PT)")
		name = get_input("通貨名 (例: 楽天ポイント)")
		unit = get_input("表示単位 (例: 円, pt)", required=False)
		start_in = get_input("出現日 YYYYMMDD (任意)", required=False)
		start_at = parse_date_input(start_in) if start_in else None
		end_in = get_input("消滅日 YYYYMMDD (任意)", required=False)
		end_at = parse_date_input(end_in) if end_in else None
		successor_id = self._select_currency("継承先通貨", required=False)

		cur = self.db.cursor
		cur.execute("""
			INSERT INTO m_currencies (code, name, display_unit, start_at, end_at, successor_id)
			VALUES (?, ?, ?, ?, ?, ?)
		""", (code, name, unit, start_at, end_at, successor_id))
		self.db.conn.commit()
		print(f"通貨を登録しました (ID: {cur.lastrowid})")

	def register_currency_rate(self):
		"""t_currency_rates の全キー (currency_id, rate_to_jpy, change_type, effective_at) を登録"""
		print("\n=== 為替レート登録 (t_currency_rates) ===")
		currency_id = self._select_currency("対象通貨")
		rate = get_input("1単位あたりの円価格", cast_func=float)
		t_in = get_input("種類 (1:VALUE_ADJUST=為替変動 2:QUANTITY_ADJUST=デノミ等) [def:1]", required=False)
		change_type = 'QUANTITY_ADJUST' if t_in == '2' else 'VALUE_ADJUST'
		eff_in = get_input("適用日 YYYYMMDD (Enter=今日)", required=False)
		effective_at = parse_date_input(eff_in) if eff_in else datetime_to_serial(datetime.datetime.now())

		cur = self.db.cursor
		cur.execute("""
			INSERT INTO t_currency_rates (currency_id, rate_to_jpy, change_type, effective_at)
			VALUES (?, ?, ?, ?)
		""", (currency_id, rate, change_type, effective_at))
		self.db.conn.commit()
		print("レートを登録しました。")

	def show_currencies(self):
		"""m_currencies の全キーと最新レート(t_currency_rates)を一覧表示"""
		cur = self.db.cursor
		cur.execute("""
			SELECT c.*, s.name AS successor_name,
				(SELECT r.rate_to_jpy FROM t_currency_rates r
				 WHERE r.currency_id = c.id ORDER BY r.effective_at DESC LIMIT 1) AS latest_rate
			FROM m_currencies c
			LEFT JOIN m_currencies s ON c.successor_id = s.id
			ORDER BY c.id
		""")
		rows = cur.fetchall()
		print("\n=== 通貨一覧 ===")
		cols = [("ID", 4, 'left'), ("コード", 7, 'left'), ("通貨名", 18, 'left'), ("単位", 4, 'left'),
				("開始", 11, 'left'), ("終了", 11, 'left'), ("継承先", 14, 'left'), ("最新レート", 10, 'right')]
		print_header(cols)
		for r in rows:
			start = format_serial(r['start_at'], "%Y/%m/%d") if r['start_at'] else "---"
			end = format_serial(r['end_at'], "%Y/%m/%d") if r['end_at'] else "---"
			rate = f"{r['latest_rate']:g}" if r['latest_rate'] is not None else "---"
			print_row([
				(str(r['id']), 4, 'left'), (r['code'], 7, 'left'), (r['name'], 18, 'left'),
				(r['display_unit'] or "", 4, 'left'), (start, 11, 'left'), (end, 11, 'left'),
				(r['successor_name'] or "---", 14, 'left'), (rate, 10, 'right')
			])

	def register_wallet(self):
		"""m_wallets の全キー (name, currency_id, wallet_group, is_active) を登録"""
		print("\n=== 財布登録 (m_wallets) ===")
		name = get_input("財布名")
		currency_id = self._select_currency("通貨")
		print("種類: 1:CASH(現金) 2:BANK(銀行) 3:POINT(ポイント) 4:RISKY(投資)")
		g_in = get_input("選択 [def:1]", required=False)
		wallet_group = {'2': 'BANK', '3': 'POINT', '4': 'RISKY'}.get(g_in, 'CASH')

		cur = self.db.cursor
		cur.execute("""
			INSERT INTO m_wallets (name, currency_id, wallet_group, is_active)
			VALUES (?, ?, ?, 1)
		""", (name, currency_id, wallet_group))
		wallet_id = cur.lastrowid
		# 残高スナップショット (0) を初期作成
		cur.execute("INSERT INTO t_payments (wallet_id, amount, remaining_amount) VALUES (?, 0, 0)", (wallet_id,))
		cur.execute("""
			INSERT INTO t_wallet_balances (wallet_id, current_amount, updated_at)
			VALUES (?, 0, ?)
		""", (wallet_id, datetime_to_serial(datetime.datetime.now())))
		self.db.conn.commit()
		print(f"財布を登録しました (ID: {wallet_id})")

	def close_wallet(self):
		"""m_wallets の is_active=0 と closed_at を設定する (財布廃止)"""
		print("\n=== 財布廃止 (m_wallets) ===")
		cur = self.db.cursor
		cur.execute("SELECT id, name FROM m_wallets WHERE is_active = 1 ORDER BY id")
		rows = cur.fetchall()
		if not rows:
			print("有効な財布がありません。")
			return
		for r in rows:
			print(f"  {r['id']}: {r['name']}")
		sel = get_input("廃止する財布ID (Enter=キャンセル)", required=False)
		if not sel or not sel.isdigit(): return
		wid = int(sel)
		target = next((r for r in rows if r['id'] == wid), None)
		if not target:
			print("無効なIDです。")
			return
		if not ask_yes_no(f"「{target['name']}」を廃止しますか？ (y/N)"):
			return
		cur.execute("""
			UPDATE m_wallets SET is_active = 0, closed_at = ? WHERE id = ?
		""", (datetime_to_serial(datetime.datetime.now()), wid))
		self.db.conn.commit()
		print("廃止しました。")

	# --- III. カテゴリ (m_categories) ---

	def register_category(self):
		"""m_categories の全キー (name, type) を登録 (type=NULL可)"""
		print("\n=== カテゴリ登録 (m_categories) ===")
		name = get_input("カテゴリ名")
		t_in = get_input("種類 (1:EXPENSE 2:INCOME 3:なし=NULL) [def:1]", required=False)
		cat_type = {'2': 'INCOME'}.get(t_in, 'EXPENSE') if t_in != '3' else None
		cur = self.db.cursor
		cur.execute("INSERT INTO m_categories (name, type) VALUES (?, ?)", (name, cat_type))
		self.db.conn.commit()
		print(f"カテゴリを登録しました (ID: {cur.lastrowid})")

	# --- II. 食品マスタ (m_foods_universal / m_foods_measured / m_foods_processed) ---

	def register_or_edit_food_master(self):
		"""食品マスタの全キーを登録/編集する (栄養素・味覚を含む)"""
		print("\n=== 食品マスタ登録/編集 ===")
		print(" 1: UNIVERSAL(普遍的食品) 2: MEASURED(計測食品) 3: PROCESSED(加工食品・外食)")
		sel = get_input("種別", cast_func=str)
		f_type = {'1': 'UNIVERSAL', '2': 'MEASURED', '3': 'PROCESSED'}.get(sel)
		if not f_type:
			print("無効な種別です。")
			return
		table = table_map[f_type]

		target_id = None
		search = ""
		while True:
			search = get_input("食品名 (検索)")
			candidates = self.find_food_master_fuzzy_strict(search, f_type)
			exact = next((c for c in candidates if c['name'] == search), None)
			if exact:
				target_id = exact['id']
				print(f"既存マスタ「{exact['name']}」を編集します。")
				break
			if candidates:
				for i, c in enumerate(candidates):
					print(f"  {i+1}: {c['name']}")
				print(" n: この名前で新規登録, s: 再検索")
				ans = get_input("選択", cast_func=str).lower()
				if ans.isdigit() and 1 <= int(ans) <= len(candidates):
					target_id = candidates[int(ans) - 1]['id']
					break
				if ans == 'n':
					break
				continue  # 再検索
			ans = get_input("候補なし。n: 新規登録, s: 再検索", cast_func=str).lower()
			if ans in ('n', ''):
				break

		if target_id:
			cur = self.db.cursor
			cur.execute(f"SELECT name FROM {table} WHERE id = ?", (target_id,))
			current_name = cur.fetchone()['name']
			name = get_input(f"食品名 [def: {current_name}]", required=False) or current_name
		else:
			name = get_input("食品名", required=False) or search
		data = self._ask_food_fields(f_type, target_id)

		cur = self.db.cursor
		if target_id:
			sets = ", ".join(f"{k} = ?" for k in data)
			cur.execute(
				f"UPDATE {table} SET name = ?, {sets} WHERE id = ?",
				[name] + list(data.values()) + [target_id]
			)
		else:
			cols = ["name"] + list(data.keys())
			ph = ", ".join(["?"] * len(cols))
			cur.execute(
				f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({ph})",
				[name] + list(data.values())
			)
		self.db.conn.commit()
		print("食品マスタを保存しました。")

	def _ask_food_fields(self, f_type, food_id=None):
		"""食品種別固有の属性 + 栄養素 + 味覚10種の全キーを入力させる"""
		cur = self.db.cursor
		current = None
		if food_id:
			cur.execute(f"SELECT * FROM {table_map[f_type]} WHERE id = ?", (food_id,))
			current = cur.fetchone()

		def cur_val(key, default=None):
			if current is not None and current[key] is not None:
				return current[key]
			return default

		def ask(key, label, cast_func=float, default=None):
			v = get_input(f"{label} [def: {cur_val(key, default)}]", required=False, cast_func=cast_func)
			return v if v is not None else cur_val(key, default)

		data = {}
		if f_type == 'UNIVERSAL':
			data['standard_unit_name'] = ask('standard_unit_name', "標準単位名(個/本/枚)", cast_func=str)
			data['standard_weight_g'] = ask('standard_weight_g', "標準重量(g)")
			data['edible_part_rate'] = ask('edible_part_rate', "可食部率(0-1)")
			data['shelf_life_days_guideline'] = ask('shelf_life_days_guideline', "冷蔵目安日数(0.5=12時間)")
		elif f_type == 'MEASURED':
			v = get_input(f"調味料フラグ (y/n) [def: {'y' if cur_val('is_seasoning', 1) else 'n'}]", required=False)
			data['is_seasoning'] = cur_val('is_seasoning', 1) if not v else (1 if v.lower() == 'y' else 0)
		elif f_type == 'PROCESSED':
			data['manufacturer'] = ask('manufacturer', "製造会社/チェーン名", cast_func=str)
			data['serving_name'] = ask('serving_name', "1食分の名称", cast_func=str, default='1食')
			data['weight_per_serving_g'] = ask('weight_per_serving_g', "1食あたり重量(g)")

		unit_note = " (100gあたり)" if f_type == 'MEASURED' else " (1単位あたり)"
		for key, label in NUTRIENT_COLUMNS:
			data[key] = ask(key, label + unit_note)
		for key, label in TASTE_COLUMNS:
			data[key] = ask(key, label)
		return data

	# --- VI. 還元権利 (m_reward_rules / m_reward_source_wallets / t_reward_logs) ---

	def register_reward_rule(self):
		"""m_reward_rules の全キー + 還元対象財布 (m_reward_source_wallets) を登録"""
		print("\n=== 還元ルール登録 (m_reward_rules) ===")
		name = get_input("ルール名 (例: カード1%還元)")
		target_wallet_id = self._select_wallet("還元先財布(ポイントが貯まる財布)")
		unit_amount = get_input("unit_amount (この円数につき) [def: 200]", required=False, cast_func=int) or 200
		grant_amount = get_input("grant_amount (付与pt) [def: 1]", required=False, cast_func=int) or 1
		p_in = get_input("period_type (1:TRANSACTION=取引毎 2:MONTHLY=月累計 3:YEARLY=年累計) [def:1]", required=False)
		period_type = {'2': 'MONTHLY', '3': 'YEARLY'}.get(p_in, 'TRANSACTION')
		period_start_day = None
		if period_type != 'TRANSACTION':
			period_start_day = get_input("period_start_day (日 or 年始からの累計日数, 空=暦通り)", required=False, cast_func=int)
		max_in = get_input("max_times_per_period (空/0=無制限)", required=False, cast_func=int)
		max_times = max_in if max_in else None

		cur = self.db.cursor
		cur.execute("""
			INSERT INTO m_reward_rules
				(name, target_wallet_id, unit_amount, grant_amount, period_type, period_start_day, max_times_per_period)
			VALUES (?, ?, ?, ?, ?, ?, ?)
		""", (name, target_wallet_id, unit_amount, grant_amount, period_type, period_start_day, max_times))
		rule_id = cur.lastrowid

		print("--- 還元対象財布 (どの財布からの支払いで発生するか) ---")
		while True:
			wid = self._select_wallet("対象財布 (Enter=終了)", required=False)
			if wid is None: break
			cur.execute("""
				INSERT OR IGNORE INTO m_reward_source_wallets (rule_id, source_wallet_id)
				VALUES (?, ?)
			""", (rule_id, wid))
		self.db.conn.commit()
		print("還元ルールを登録しました。")

	def show_reward_rules(self):
		"""m_reward_rules と m_reward_source_wallets の全キーを一覧表示"""
		cur = self.db.cursor
		cur.execute("""
			SELECT r.*, w.name AS target_name
			FROM m_reward_rules r
			JOIN m_wallets w ON r.target_wallet_id = w.id
			ORDER BY r.id
		""")
		rows = cur.fetchall()
		print("\n=== 還元ルール一覧 ===")
		if not rows:
			print("ルールがありません。")
			return
		for r in rows:
			cur.execute("""
				SELECT w.name FROM m_reward_source_wallets s
				JOIN m_wallets w ON s.source_wallet_id = w.id
				WHERE s.rule_id = ? ORDER BY w.id
			""", (r['id'],))
			sources = ", ".join(x['name'] for x in cur.fetchall()) or "---"
			psd = f", 区切り{r['period_start_day']}" if r['period_start_day'] is not None else ""
			mtp = f", 上限{r['max_times_per_period']}回" if r['max_times_per_period'] else ""
			print(f" [{r['id']}] {r['name']}")
			print(f"    還元先: {r['target_name']} / {r['unit_amount']}円→{r['grant_amount']}pt / {r['period_type']}{psd}{mtp}")
			print(f"    対象財布: {sources}")

	def _derive_granted_points(self, rule_id, rule, wallet_id, payment_id, amount, trans_at):
		"""行使ログ1件あたりの付与ポイントを台帳から導出する (granted_points列は保持しないため)。
		確定時 (_calc_grant_points) と同一の式を、その時点までの行使ログに限定して再現する。"""
		spend = int(-amount) if amount is not None and amount < 0 else 0
		return self._calc_grant_points(rule_id, rule, wallet_id, spend, trans_at, payment_id=payment_id)

	def _calc_grant_points(self, rule_id, rule, wallet_id, spend, trans_at, payment_id=None):
		"""行使する支払いに対して発生するポイント数を導出する。
		累計の基準は t_reward_logs に紐付いた支払いのみ (未行使の支払いは累計に含まれない)。
		payment_id=None: 行使前のプレビュー (行使ログ未記録の支払い)
		payment_id指定 : 確定済みの行使ログから当時の付与ptを復元"""
		unit = int(rule['unit_amount']) if rule['unit_amount'] and int(rule['unit_amount']) > 0 else 200
		grant = int(rule['grant_amount']) if rule['grant_amount'] and int(rule['grant_amount']) > 0 else 1
		ptype = rule['period_type'] or 'TRANSACTION'
		cur = self.db.cursor
		if ptype == 'TRANSACTION':
			# 取引ごとの切り捨て計算 (例: 200円で1pt -> 198円なら0pt)
			if spend is None or spend <= 0: return 0
			return (spend // unit) * grant
		if trans_at is None: return 0
		s, e = get_rule_period(ptype, rule['period_start_day'], trans_at)

		def logged_sum(cmp_op=None, bound=None):
			# このルールが行使された (ログの付いた) 支払いの期間内累計
			q = """
				SELECT COALESCE(SUM(-p.amount), 0) FROM t_reward_logs rl
				JOIN t_payments p ON rl.payment_id = p.id
				JOIN t_transactions t ON p.transaction_id = t.id
				WHERE rl.rule_id = ? AND p.wallet_id = ? AND p.amount < 0
				AND t.transaction_at BETWEEN ? AND ?
			"""
			params = [rule_id, wallet_id, s, e]
			if cmp_op:
				q += f" AND p.id {cmp_op} ?"
				params.append(bound)
			cur.execute(q, params)
			return int(cur.fetchone()[0])

		if payment_id is None:
			# プレビュー: 既行使ぶんの累計 + 今回 (今回のログは未記録なので id 束縛は不要)
			cum_excl = logged_sum()
			return ((cum_excl + spend) // unit) * grant - (cum_excl // unit) * grant
		# 復元: 今回を含む累計 - 今回を除く累計
		cum_excl = logged_sum("<", payment_id)
		cum_incl = logged_sum("<=", payment_id)
		return (cum_incl // unit) * grant - (cum_excl // unit) * grant

	def show_reward_logs(self):
		"""t_reward_logs (payment_id, rule_id) を直近50件表示 (付与ptは台帳から導出)"""
		cur = self.db.cursor
		cur.execute("""
			SELECT rl.id, rl.payment_id, rl.rule_id, r.name AS rule_name,
				r.unit_amount, r.grant_amount, r.period_type, r.period_start_day,
				p.amount, p.wallet_id, t.transaction_at
			FROM t_reward_logs rl
			JOIN m_reward_rules r ON rl.rule_id = r.id
			JOIN t_payments p ON rl.payment_id = p.id
			LEFT JOIN t_transactions t ON p.transaction_id = t.id
			ORDER BY rl.id DESC LIMIT 50
		""")
		rows = cur.fetchall()
		print("\n=== 還元ログ (直近50件) ===")
		if not rows:
			print("ログがありません。")
			return
		cols = [("ID", 5, 'left'), ("日時", 17, 'left'), ("ルール", 32, 'left'), ("支払額", 10, 'right'), ("付与pt", 7, 'right')]
		print_header(cols)
		for r in rows:
			d = format_serial(r['transaction_at'], "%Y/%m/%d %H:%M") if r['transaction_at'] else "---"
			pts = self._derive_granted_points(r['rule_id'], r, r['wallet_id'], r['payment_id'], r['amount'], r['transaction_at'])
			print_row([
				(str(r['id']), 5, 'left'), (d, 17, 'left'), (r['rule_name'], 32, 'left'),
				(str(r['amount']), 10, 'right'), (str(pts), 7, 'right')
			])

# ==========================================
# 3. レポートマネージャ (完全版)
# ==========================================
class ReportManager:
	def __init__(self, db: Database):
		self.db = db

	# --- 共通ヘルパー: 表出力 (モジュール関数 print_header/print_row へ委譲) ---
	def _print_header(self, cols):
		print_header(cols)

	def _print_row(self, cols):
		print_row(cols)

	# --- データ取得ロジック ---
	def _fetch_daily_nutrition(self, start_serial, end_serial):
		"""
		指定期間の栄養素を日別(serial)で集計して辞書で返す
		対象: 'EAT_NOW'(購入時即食) + 'SELF'(在庫消費)
		除外: 廃棄(DISCARD)や譲渡(GIFT)など
		"""
		cur = self.db.cursor
		# 栄養素と味覚のカラム定義 (スキーマに基づき energy_kcal, protein_g, fat_g, carb_g, salt_equiv_g, taste_...)
		base_nutrients = ['energy_kcal', 'protein_g', 'fat_g', 'carb_g', 'salt_equiv_g']
		tastes = ['taste_sweet', 'taste_salty', 'taste_sour', 'taste_bitter', 'taste_umami',
				'taste_pungent', 'taste_cooling', 'taste_astringency', 'taste_richness', 'taste_sharpness']
		all_fields = base_nutrients + tastes

		# 栄養素計算式 (Measuredは100gあたり、それ以外は1単位あたり)
		def calc_field(field):
			return f"""
			SUM(
				CASE
					WHEN f_type = 'MEASURED' THEN qty * (COALESCE(fm.{field}, 0) / 100.0)
					WHEN f_type = 'UNIVERSAL' THEN qty * COALESCE(fu.{field}, 0)
					WHEN f_type IN ('PROCESSED', 'OUT_EAT') THEN qty * COALESCE(fp.{field}, 0)
					ELSE 0
				END
			) as {field}
			"""

		fields_sql = ", ".join([calc_field(f) for f in all_fields])

		sql = f"""
		SELECT
			target_date,
			{fields_sql}
		FROM (
			-- 直接消費 (取引明細のEAT_NOW)
			SELECT
				CAST(t.transaction_at AS INTEGER) as target_date,
				td.food_type as f_type,
				td.food_id as f_id,
				td.quantity as qty
			FROM t_transaction_details td
			JOIN t_transactions t ON td.transaction_id = t.id
			WHERE td.destination = 'EAT_NOW'

			UNION ALL

			-- 在庫消費 (SELF)
			SELECT
				CAST(ml.eaten_at AS INTEGER) as target_date,
				td.food_type as f_type,
				td.food_id as f_id,
				md.amount_consumed as qty
			FROM t_meal_details md
			JOIN t_meal_logs ml ON md.meal_id = ml.id
			JOIN t_transaction_details td ON md.detail_id = td.id
			WHERE md.consume_type = 'SELF'
		) as combined
		LEFT JOIN m_foods_measured fm ON f_id = fm.id AND f_type = 'MEASURED'
		LEFT JOIN m_foods_universal fu ON f_id = fu.id AND f_type = 'UNIVERSAL'
		LEFT JOIN m_foods_processed fp ON f_id = fp.id AND (f_type = 'PROCESSED' OR f_type = 'OUT_EAT')
		WHERE target_date BETWEEN ? AND ?
		GROUP BY target_date
		ORDER BY target_date
		"""

		cur.execute(sql, (int(start_serial), int(end_serial)))
		return cur.fetchall()

	# --- 表示メソッド ---

	def show_wallets(self):
		cur = self.db.cursor
		cur.execute("""
			SELECT w.name, c.display_unit, COALESCE(wb.current_amount, 0) as total
			FROM m_wallets w JOIN m_currencies c ON w.currency_id = c.id
			LEFT JOIN t_wallet_balances wb ON w.id = wb.wallet_id
			WHERE w.is_active = 1 ORDER BY w.id
		""")
		print("\n=== 財布残高 ===")
		cols = [("財布名", 32, 'left'), ("残高", 12, 'right')]
		self._print_header(cols)
		for r in cur.fetchall():
			amt = f"{int(r['total']):,}{r['display_unit']}"
			self._print_row([(r['name'], 32, 'left'), (amt, 12, 'right')])

	def show_inventory(self):
		"""
		最新の在庫一覧を表示。
		期限(limit_date)がない場合、m_foods_universalの目安(shelf_life_days_guideline)
		を購入日に加算して動的に計算し「目安」として表示します。
		"""
		# 1. データの取得
		# t_inventory(残量) -> t_transaction_details(期限、場所、名前)
		# -> t_transactions(購入日) -> m_foods_universal(目安日数)
		sql = """
		SELECT
			inv.id as inv_id,
			td.item_name_receipt,
			inv.current_quantity,
			t.transaction_at,
			td.destination as location,
			td.limit_date,
			td.limit_type,
			u.shelf_life_days_guideline
		FROM t_inventory inv
		JOIN t_transaction_details td ON inv.detail_id = td.id
		JOIN t_transactions t ON td.transaction_id = t.id
		LEFT JOIN m_foods_universal u ON td.food_id = u.id AND td.food_type = 'UNIVERSAL'
		WHERE inv.current_quantity > 0
		ORDER BY COALESCE(td.limit_date, t.transaction_at + COALESCE(u.shelf_life_days_guideline, 9999)) ASC
		"""

		cur = self.db.cursor
		cur.execute(sql)
		rows = cur.fetchall()

		if not rows:
			print("現在、在庫はありません。")
			return

		print("\n=== 食品残高 ===")
		# 2. ヘッダー表示
		cols_config = [("商品名", 32, 'left'), ("場所", 8, 'left'), ("残量", 5, 'right'), ("期限", 12, 'left'), ("期限状態", 12, 'left')]
		self._print_header(cols_config)

		now_serial = datetime_to_serial(datetime.datetime.now())

		for r in rows:
			# --- 期限の決定ロジック ---
			display_date = None
			label = ""

			if r['limit_date']:
				# A. 実期限(入力済み)がある場合
				display_date = r['limit_date']
				label = "(消費)" if r['limit_type'] == 'CONSUMPTION' else "(賞味)"
			elif r['shelf_life_days_guideline'] is not None:
				# B. 実期限はないが、マスタに目安がある場合
				# 購入日(transaction_at) + 目安日数
				display_date = r['transaction_at'] + r['shelf_life_days_guideline']
				label = "(目安)" # 目安

			# 日付文字列の作成
			date_str = format_serial(display_date, "%m/%d") if display_date else "---"

			# 状態（期限切れ・今日が期限のアラート）
			status = ""
			if display_date:
				if display_date < now_serial:
					status = "期限切れ" if r['limit_date'] else "目安期限超過"
				elif display_date < now_serial + 2: # 2日以内
					status = "すぐ"

			# 場所
			location = {'FRIDGE':'冷蔵庫','FREEZER':'冷凍庫','PANTRY':'常温保存'}.get(r['location'], '')

			# 3. 行の表示
			self._print_row([(r['item_name_receipt'], 32, 'left'), (location, 8, 'left'), (f"{r['current_quantity']:>5.1f}", 5, 'right'), (f"{date_str}{label}", 12, 'left'), (status, 12, 'left')])

	def _list_transactions(self, s, e):
		cur = self.db.cursor
		sql = """
			SELECT t.id, t.transaction_at, t.transaction_name, b.name as brand,
			COALESCE(SUM(p.amount),0) as total
			FROM t_transactions t
			LEFT JOIN m_store_branches sb ON t.branch_id=sb.id
			LEFT JOIN m_brands b ON sb.brand_id=b.id
			LEFT JOIN t_payments p ON t.id=p.transaction_id
			WHERE t.transaction_at BETWEEN ? AND ?
			GROUP BY t.id ORDER BY t.transaction_at DESC
		"""
		cur.execute(sql, (s, e))
		rows = cur.fetchall()
		if not rows:
			print("該当なし")
			return

		print(f"\n=== 取引一覧 ({len(rows)}件) ===")
		cols = [("No", 4, 'left'), ("日時", 16, 'left'), ("取引名", 32, 'left'), ("ブランド", 20, 'left'), ("金額", 10, 'right')]
		self._print_header(cols)

		t_ids = []
		for i, r in enumerate(rows):
			name = r['transaction_name'] or "---"
			brand = r['brand']
			amt = f"{int(r['total']):,}"
			dt = format_serial(r['transaction_at'], "%Y/%m/%d %H:%M")
			self._print_row([
				(str(i+1), 4, 'left'), (dt, 16, 'left'), (name, 32, 'left'), (brand, 20, 'left'), (amt, 10, 'right')
			])
			t_ids.append(r['id'])

		while True:
			sel = get_input("詳細No (Enter戻る)", required=False)
			if not sel: break
			if sel.isdigit() and 1 <= int(sel) <= len(t_ids):
				self._show_transaction_detail(t_ids[int(sel)-1])

	def _show_transaction_detail(self, trans_id):
		"""取引詳細の完全表示"""
		cur = self.db.cursor

		# 基本情報
		cur.execute("""
			SELECT t.*, b.name as brand_name, sb.branch_name
			FROM t_transactions t
			LEFT JOIN m_store_branches sb ON t.branch_id = sb.id
			LEFT JOIN m_brands b ON sb.brand_id = b.id
			WHERE t.id=?
		""", (trans_id,))
		t = cur.fetchone()

		title = t['transaction_name'] or t['brand_name'] or "名称なし"
		date_str = format_serial(t['transaction_at'])
		print(f"\n>>> 取引詳細 [ID:{t['id']}] {date_str} {title}")

		# 明細
		print("\n [購入明細]")
		cols_d = [("商品名", 20, 'left'), ("単価", 8, 'right'), ("数量", 6, 'right'), ("小計", 8, 'right'), ("行先", 6, 'center')]
		self._print_header(cols_d)

		cur.execute("SELECT * FROM t_transaction_details WHERE transaction_id=?", (trans_id,))
		details = cur.fetchall()

		calc_sum = 0
		for d in details:
			gross = int(d['unit_price_ex_tax'] * d['quantity'] * (1 + d['tax_rate']))
			calc_sum += gross
			dest_map = {'EAT_NOW':'即食', 'FRIDGE':'冷蔵', 'FREEZER':'冷凍', 'PANTRY':'常温', 'GIFT':'譲渡'}
			dest_str = dest_map.get(d['destination'], '他')

			item_name = d['item_name_receipt']
			# 中古・評価の表示 (is_used, condition_rank)
			if d['is_used']:
				item_name += f"〔中古{d['condition_rank'] or '-'}〕"

			self._print_row([
				(item_name, 20, 'left'),
				(f"{int(d['unit_price_ex_tax'])}", 8, 'right'),
				(f"{d['quantity']:g}", 6, 'right'),
				(f"{gross}", 8, 'right'),
				(dest_str, 6, 'center')
			])

		print()
		print(f" 計算合計: {calc_sum} 円")
		if t['tax_adjustment_jpy']:
			print(f" 税・端数調整: {t['tax_adjustment_jpy']:+d} 円")
		print(f" 確定総額: {abs(int(t['total_amount_jpy']))} 円 ({'収入' if t['total_amount_jpy'] < 0 else '支出'})")

		# 決済
		print("\n [決済内訳]")
		cols_p = [("財布", 32, 'left'), ("金額", 10, 'right'), ("種別", 6, 'center'), ("備考", 20, 'left')]
		self._print_header(cols_p)

		cur.execute("""
			SELECT p.*, w.name as wallet_name
			FROM t_payments p
			JOIN m_wallets w ON p.wallet_id=w.id
			WHERE transaction_id=?
		""", (trans_id,))

		for p in cur.fetchall():
			io_type = "収入" if p['amount'] > 0 else "支出"
			notes = []
			# payment_type: MAIN/SUB/INDEPENDENT
			ptype_map = {'MAIN':'本', 'SUB':'付随', 'INDEPENDENT':'独立'}
			notes.append(ptype_map.get(p['payment_type'], '本'))
			if p['expiry_at']: notes.append(f"限{format_serial(p['expiry_at'], '%y/%m/%d')}")
			if p['usage_restriction']: notes.append(p['usage_restriction'])
			if p['note']: notes.append(p['note'])
			note_str = " ".join(notes)

			self._print_row([
				(p['wallet_name'], 32, 'left'),
				(f"{abs(int(p['amount']))}", 10, 'right'),
				(io_type, 6, 'center'),
				(note_str, 20, 'left')
			])
		print("")

		# レシート画像 (t_transaction_images)
		cur.execute("""
			SELECT * FROM t_transaction_images
			WHERE transaction_id=? ORDER BY display_order, id
		""", (trans_id,))
		images = cur.fetchall()
		print(" [レシート画像]")
		if images:
			for img in images:
				cap = format_serial(img['captured_at'], "%y/%m/%d") if img['captured_at'] else "---"
				note = f" ({img['note']})" if img['note'] else ""
				print(f"  {img['display_order']}. {img['file_name']} {cap}{note}")
		else:
			print("  なし")
		if ask_yes_no("画像を追加しますか？ (y/N)"):
			fname = get_input("ファイル名/パス")
			disp_in = get_input("表示順 [def:続き]", required=False, cast_func=int)
			disp = disp_in if disp_in else (max(i['display_order'] for i in images) + 1 if images else 1)
			cap_in = get_input("撮影日 YYYYMMDD (Enter=今日)", required=False)
			captured_at = parse_date_input(cap_in) if cap_in else datetime_to_serial(datetime.datetime.now())
			note = get_input("メモ (裏面など)", required=False)
			cur.execute("""
				INSERT INTO t_transaction_images (transaction_id, file_name, display_order, captured_at, note)
				VALUES (?, ?, ?, ?, ?)
			""", (trans_id, fname, disp, captured_at, note))
			self.db.conn.commit()
			print("画像情報を登録しました。")

	def show_recent_transactions(self):
		now = datetime.datetime.now()
		start = datetime_to_serial(now - timedelta(days=30))
		end = datetime_to_serial(now)
		self._list_transactions(start, end)

	def show_monthly_transactions(self):
		ym = get_input("年月(YYYYMM)")
		s, e = get_month_range(ym)
		if s: self._list_transactions(s, e)
		else: print("日付エラー")

	# --- 栄養素レポート機能 ---

	def show_daily_nutrition_report(self, start_serial, end_serial, title="栄養素レポート"):
		"""指定期間の日別集計リストと平均を表示"""
		data = self._fetch_daily_nutrition(start_serial, end_serial)

		s_dt = serial_to_datetime(start_serial)
		e_dt = serial_to_datetime(end_serial)
		days = (e_dt - s_dt).days + 1

		print(f"\n=== {title} ===")
		cols = [
			("日付", 10, 'left'), ("Kcal", 8, 'right'), ("Prot", 6, 'right'),
			("Fat", 6, 'right'), ("Carb", 6, 'right'), ("Salt", 6, 'right')
		]
		self._print_header(cols)

		total_k, total_p, total_f, total_c, total_s = 0, 0, 0, 0, 0

		for i in range(days):
			curr_dt = s_dt + timedelta(days=i)
			curr_serial = int(datetime_to_serial(curr_dt))

			row = data.get(curr_serial, {'kcal':0, 'prot':0, 'fat':0, 'carb':0, 'salt':0})

			d_str = curr_dt.strftime("%m/%d")
			self._print_row([
				(d_str, 10, 'left'),
				(f"{int(row['kcal'])}", 8, 'right'),
				(f"{row['prot']:.1f}", 6, 'right'),
				(f"{row['fat']:.1f}", 6, 'right'),
				(f"{row['carb']:.1f}", 6, 'right'),
				(f"{row['salt']:.1f}", 6, 'right')
			])

			total_k += row['kcal']
			total_p += row['prot']
			total_f += row['fat']
			total_c += row['carb']
			total_s += row['salt']

		print("-" * 50)
		self._print_row([
			("合計", 10, 'center'),
			(f"{int(total_k)}", 8, 'right'),
			(f"{total_p:.0f}", 6, 'right'),
			(f"{total_f:.0f}", 6, 'right'),
			(f"{total_c:.0f}", 6, 'right'),
			(f"{total_s:.0f}", 6, 'right')
		])

		if days > 0:
			self._print_row([
				("1日平均", 10, 'center'),
				(f"{int(total_k/days)}", 8, 'right'),
				(f"{total_p/days:.1f}", 6, 'right'),
				(f"{total_f/days:.1f}", 6, 'right'),
				(f"{total_c/days:.1f}", 6, 'right'),
				(f"{total_s/days:.1f}", 6, 'right')
			])

	def show_recent_month_nutrition(self):
		end_dt = datetime.datetime.now()
		start_dt = end_dt - timedelta(days=29)
		s = datetime_to_serial(start_dt)
		e = datetime_to_serial(end_dt)
		self.show_daily_nutrition_report(s, e, "直近30日の栄養素")

	def show_monthly_nutrition(self):
		ym = get_input("年月(YYYYMM)")
		s, e = get_month_range(ym)
		if s:
			self.show_daily_nutrition_report(s, e, f"{ym} の栄養素")
		else:
			print("日付エラー")

	def show_yearly_nutrition_report(self):
		"""直近1年の月別平均"""
		now = datetime.datetime.now()
		months = []
		for i in range(11, -1, -1):
			d = now - timedelta(days=30*i)
			y, m = d.year, d.month
			months.append((y, m))
		months = sorted(list(set(months)))[-12:]

		print("\n=== 直近1年の栄養素（1日平均） ===")
		cols = [
			("年月", 8, 'left'), ("AvgKcal", 8, 'right'), ("AvgProt", 8, 'right'),
			("AvgFat", 8, 'right'), ("AvgCarb", 8, 'right'), ("AvgSalt", 8, 'right')
		]
		self._print_header(cols)

		for y, m in months:
			ym_str = f"{y}{m:02d}"
			s, e = get_month_range(ym_str)
			if not s: continue

			days = (serial_to_datetime(e) - serial_to_datetime(s)).days + 1
			data = self._fetch_daily_nutrition(s, e)

			t_k, t_p, t_f, t_c, t_s = 0, 0, 0, 0, 0
			for row in data.values():
				t_k += row['kcal']
				t_p += row['prot']
				t_f += row['fat']
				t_c += row['carb']
				t_s += row['salt']

			if days > 0:
				self._print_row([
					(f"{y}/{m:02d}", 8, 'left'),
					(f"{int(t_k/days)}", 8, 'right'),
					(f"{t_p/days:.1f}", 8, 'right'),
					(f"{t_f/days:.1f}", 8, 'right'),
					(f"{t_c/days:.1f}", 8, 'right'),
					(f"{t_s/days:.1f}", 8, 'right')
				])

# ==========================================
# 4. 取引・消費マネージャ (完全版)
# ==========================================
class TransactionManager:
	def __init__(self, db: Database, master_mgr: MasterManager):
		self.db = db
		self.master_mgr = master_mgr

	def create_transaction(self):
		print("\n=== 新規取引入力 ===")
		cur = self.db.cursor
		now_dt = datetime.datetime.now()

		# --- 0. 取引基本設定 (日時・公開設定) ---
		date_prompt = f"取引日時 YYYYMMDDHHMM (Enter: {now_dt.strftime('%Y/%m/%d %H:%M')})"
		date_in = get_input(date_prompt, required=False)
		if date_in and len(date_in) == 12 and date_in.isdigit():
			y, m, d = int(date_in[0:4]), int(date_in[4:6]), int(date_in[6:8])
			H, M = int(date_in[8:10]), int(date_in[10:12])
			tx_date_serial = datetime_to_serial(datetime.datetime(y, m, d, H, M))
		elif date_in and len(date_in) == 8 and date_in.isdigit():
			# 日付のみ指定の場合はその日の00:00
			y, m, d = int(date_in[0:4]), int(date_in[4:6]), int(date_in[6:8])
			tx_date_serial = datetime_to_serial(datetime.datetime(y, m, d, 0, 0))
		else:
			tx_date_serial = datetime_to_serial(now_dt)

		# 公開フラグ (nの場合は「非公式/レシートなし」として税率0%を適用) ※自己責任
		is_pub_in = get_input("正式な取引(公開)ですか？ (y:はい/n:非公開・お小遣い等) [def:y]", required=False)
		is_public = 0 if is_pub_in and is_pub_in.lower() == 'n' else 1

		# A. 店舗情報
		brand_id, branch_id = None, None

		while True:
			b_in = get_input("ブランド名 (Enterでスキップ/rで再入力)", required=False)
			if not b_in: break
			if b_in.lower() == 'r': continue

			# --- ブランド検索 ---
			cur.execute("SELECT id, name FROM m_brands")
			all_brands = cur.fetchall()
			brand_names = [r['name'] for r in all_brands]

			# 完全一致確認
			exact_brand = next((r for r in all_brands if r['name'] == b_in), None)

			if exact_brand:
				brand_id = exact_brand['id']
				print(f" -> ブランド確定: {exact_brand['name']}")
			else:
				# あいまい検索
				matches = difflib.get_close_matches(b_in, brand_names, n=3, cutoff=0.4)
				if matches:
					print("候補ブランド:")
					for i, m in enumerate(matches): print(f" {i+1}: {m}")
					print(" n: 新規登録, r: ブランド入力からやり直し")
					sel = get_input("選択", cast_func=str).lower()
					if sel.isdigit() and 1 <= int(sel) <= len(matches):
						b_in = matches[int(sel)-1]
						brand_id = next(r['id'] for r in all_brands if r['name'] == b_in)
					elif sel == 'r': continue
					else: # n (新規)
						cur.execute("INSERT INTO m_brands (name) VALUES (?)", (b_in,))
						brand_id = cur.lastrowid
				else:
					if get_input(f"'{b_in}' は未登録です。新規登録しますか？ (y/r)", cast_func=str).lower() == 'y':
						cur.execute("INSERT INTO m_brands (name) VALUES (?)", (b_in,))
						brand_id = cur.lastrowid
					else: continue

			# --- 支店検索 ---
			while True:
				br_in = get_input(f"[{b_in}] の店舗名 (支店名/rでブランドからやり直し)", required=True)
				if br_in.lower() == 'r':
					brand_id = None
					break # 内側ループを抜けてブランド入力へ

				cur.execute("SELECT id, branch_name FROM m_store_branches WHERE brand_id=?", (brand_id,))
				all_branches = cur.fetchall()
				branch_names = [r['branch_name'] for r in all_branches]

				exact_branch = next((r for r in all_branches if r['branch_name'] == br_in), None)

				if exact_branch:
					branch_id = exact_branch['id']
					print(f" -> 店舗確定: {exact_branch['branch_name']}")
				else:
					matches = difflib.get_close_matches(br_in, branch_names, n=3, cutoff=0.4)
					if matches:
						print("候補店舗:")
						for i, m in enumerate(matches): print(f" {i+1}: {m}")
						print(" n: 新規登録, r: 店舗入力からやり直し")
						sel = get_input("選択", cast_func=str).lower()
						if sel.isdigit() and 1 <= int(sel) <= len(matches):
							br_in = matches[int(sel)-1]
							branch_id = next(r['id'] for r in all_branches if r['branch_name'] == br_in)
						elif sel == 'r': continue
						else: # n
							cur.execute("INSERT INTO m_store_branches (brand_id, branch_name) VALUES (?, ?)", (brand_id, br_in))
							branch_id = cur.lastrowid
					else:
						if get_input(f"'{br_in}' は未登録です。新規登録しますか？ (y/r)", cast_func=str).lower() == 'y':
							cur.execute("INSERT INTO m_store_branches (brand_id, branch_name) VALUES (?, ?)", (brand_id, br_in))
							branch_id = cur.lastrowid
						else: continue
				break # 支店確定

			if branch_id: break # 全て確定して次の工程(明細入力)へ

		# --- B. 明細入力セクション ---
		item_total = 0
		details = []
		print("\n--- 明細入力 (Enterで終了) ---")
		while True:
			# 1. 商品名入力 (自由記述)
			item_name_receipt = get_input("商品名 (レシート通り)", required=False)
			if not item_name_receipt: break

			# 2. カテゴリ選択
			cur.execute("SELECT id, name FROM m_categories WHERE type='EXPENSE'")
			gen_cats = cur.fetchall()
			print(f"\n[カテゴリ選択: {item_name_receipt}]")
			print("  u: 普遍的食品,")
			print("  m: 計測食品,")
			print("  p: 加工食品,")
			print("  o: 外食")
			print("  a: 残高調整,")
			print("  x: その他(NONE)")
			for c in gen_cats:
				print(f"  {c['id']}: {c['name']}")

			cat_sel = get_input("選択", cast_func=str).lower()

			# 判定用フラグ
			f_type_map = {'u':'UNIVERSAL', 'm':'MEASURED', 'p':'PROCESSED', 'o':'OUT_EAT',
						'a':'ADJUSTMENT', 'x':'NONE'}
			final_food_type = f_type_map.get(cat_sel)
			final_category_id = int(cat_sel) if cat_sel.isdigit() else None
			final_food_id = None

			# 3. 食品カテゴリの場合のみ、食品マスタ(食品名)との紐付けループ
			if final_food_type in table_map:
				search_query = item_name_receipt
				while True:
					# 指定された種別のテーブルのみを検索
					candidates = self.master_mgr.find_food_master_fuzzy_strict(search_query, final_food_type)
					exact_match = next((c for c in candidates if c['name'] == search_query), None)

					print(f"\n食品マスタ候補 [{final_food_type}] ({search_query}):")
					if candidates:
						for i, c in enumerate(candidates):
							mark = " [完全一致]" if c['name'] == search_query else ""
							print(f"  {i+1}: {c['name']}{mark}")
						if not exact_match: print("  n: この名前で新規マスタ登録")
						print("  s: 別の名前で再検索")

						ans = get_input("選択", cast_func=str).lower()
						if ans.isdigit() and 1 <= int(ans) <= len(candidates):
							final_food_id = candidates[int(ans)-1]['id']
							break
						elif ans == 'n' and not exact_match:
							final_food_id = self.master_mgr.register_new_food_with_input(search_query, final_food_type)
							if final_food_id is None:
								continue  # 登録失敗 (重複等) → 再検索へ
							break
						elif ans == 's':
							search_query = get_input("再検索名")
							continue
					else:
						ans = get_input("候補なし。n: 新規登録, s: 再検索", cast_func=str).lower()
						if ans == 'n':
							final_food_id = self.master_mgr.register_new_food_with_input(search_query, final_food_type)
							if final_food_id is None:
								continue  # 登録失敗 (重複等) → 再検索へ
							break
						else:
							search_query = get_input("再検索名")
							continue

			# 4. 金額・数量・税・期限の入力 (共通)
			price = get_input("単価(税抜)", cast_func=int)
			qty = get_input("数量", cast_func=float)

			# 税率自動判定
			if is_public == 1:
				def_tax = 0.08 if final_food_type in ['UNIVERSAL','MEASURED','PROCESSED'] else 0.10
			else:
				# 非公開取引（お小遣いやレシートなし）は税金計算から除外 ※自己責任
				def_tax = 0.0

			tax_rate = get_input(f"税率 (def:{def_tax})", required=False, cast_func=float) or def_tax

			# 詳細パラメータ (SQL定義のフル活用)
			discount = get_input("割引額(円) [def:0]", required=False, cast_func=float) or 0
			content_amt = get_input("内容量(g等) [def:空]", required=False, cast_func=float)
			origin = get_input("産地 [def:空]", required=False)

			# 中古・評価 (t_transaction_details の is_used, condition_rank, estimated_new_price, reliability_level)
			is_used, cond_rank, est_price, rel_level = 0, None, None, None
			if ask_yes_no("中古品ですか？ (y/N)"):
				is_used = 1
				r_in = get_input("状態ランク (A/B/C/D/J)", required=False)
				cond_rank = r_in.strip().upper() if r_in and r_in.strip().upper() in ('A','B','C','D','J') else None
				est_price = get_input("新品時価格(円)", required=False, cast_func=float)
				rel_in = get_input("情報信頼度 (1-3)", required=False, cast_func=int)
				rel_level = rel_in if rel_in in (1, 2, 3) else None

			# 在庫情報の処理
			dest = "EAT_NOW"
			if final_food_type == 'OUT_EAT':
				print("  -> 外食のため、即食（栄養として計上）として処理します。")
			elif final_food_type in ['UNIVERSAL', 'MEASURED', 'PROCESSED']:
				print("行き先: 1.即食, 2.冷蔵庫, 3.冷凍庫, 4.常温保存, 5.譲渡")
				d_idx = input("> ").strip()
				dest = {'1':'EAT_NOW','2':'FRIDGE','3':'FREEZER','4':'PANTRY','5':'GIFT'}.get(d_idx, 'EAT_NOW')

			# 期限設定のロジック
			limit_date = None
			limit_type = None

			if dest in ['FRIDGE', 'FREEZER', 'PANTRY']:
				date_in = input("賞味期限又は消費期限(YYYYMMDD) [無ければ空]: ").strip()
				if date_in:
					limit_date = parse_date_input(date_in)
					# 1.消費期限, 2.賞味期限 を選択（あるいはデフォルト設定）
					t_sel = input("種類 (1.消費期限, 2.賞味期限) [デフォルト消費期限]: ").strip()
					limit_type = 'BEST_BEFORE' if t_sel == '2' else 'CONSUMPTION'

			# リストに追加
			details.append({
				'item_name_receipt': item_name_receipt,
				'food_id': final_food_id,
				'food_type': final_food_type,
				'category_id': final_category_id,
				'price': price,
				'qty': qty,
				'tax': tax_rate,
				'dest': dest,
				'limit_date': limit_date,
				'limit_type': limit_type,
				'discount': discount,
				'content': content_amt,
				'origin': origin,
				'is_used': is_used,
				'cond': cond_rank,
				'est': est_price,
				'rel': rel_level
			})
			# 合計計算 (割引を考慮)
			line_gross = (price * qty) - discount
			if line_gross < 0: line_gross = 0
			item_total += int(line_gross * (1 + tax_rate))

		# 端数調整 (t_transactions.tax_adjustment_jpy: 基本切り捨てに対する1円単位の調整)
		tax_adj = get_input("税・端数調整額(円, +−) [def:0]", required=False, cast_func=int) or 0
		final_total = item_total + tax_adj

		# --- D. 保存処理 ---
		cur.execute("""
			INSERT INTO t_transactions (branch_id, transaction_at, total_amount_jpy, is_public, tax_adjustment_jpy)
			VALUES (?, ?, ?, ?, ?)
		""", (branch_id, tx_date_serial, final_total, is_public, tax_adj))
		trans_id = cur.lastrowid
		for d in details:
			cur.execute("""
				INSERT INTO t_transaction_details
				(transaction_id, item_name_receipt, food_id, food_type, category_id, unit_price_ex_tax, quantity, tax_rate, destination, limit_date, limit_type, discount_amount, content_amount_per_unit, origin_area, is_used, condition_rank, estimated_new_price, reliability_level)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
			""", (trans_id, d['item_name_receipt'], d['food_id'], d['food_type'], d['category_id'], d['price'], d['qty'], d['tax'], d['dest'], d['limit_date'], d['limit_type'], d['discount'], d['content'], d['origin'], d['is_used'], d['cond'], d['est'], d['rel']))

			# 在庫(食品のみ) ※期限の種別は t_transaction_details.limit_type/limit_date から導出
			if d['dest'] in ['FRIDGE', 'FREEZER', 'PANTRY']:
				cur.execute("""
					INSERT INTO t_inventory (detail_id, current_quantity, updated_at)
					VALUES (?, ?, ?)
				""", (cur.lastrowid, d['qty'], tx_date_serial))

		# D. 決済処理
		if tax_adj:
			print(f"\n合計金額: {item_total}円 (調整{tax_adj:+d}円 → 確定 {final_total}円)")
		else:
			print(f"\n合計金額: {final_total}円")

		# 決済ロジック（財布選択・限定マネー消費）を起動
		self.handle_payment(trans_id)

		t_name = get_input("取引名")
		if t_name: cur.execute("UPDATE t_transactions SET transaction_name=? WHERE id=?", (t_name, trans_id))
		self.db.conn.commit()
		print("取引登録完了")

	def update_balance_snapshot(self, wallet_id, amount_delta, payment_id, expiry, restriction):
		"""
		t_wallet_balances を更新するヘルパー関数
		- wallet_id: 対象財布
		- amount_delta: 増減額（今回動いた金額）
		- payment_id: 今回作成された t_payments のID (最新の origin として使用)
		- expiry, restriction: 期間・用途属性
		"""
		now_serial = datetime_to_serial(datetime.datetime.now())
		cur = self.db.cursor

		# 1. 更新対象のバランスレコードを探す
		# 属性（期限・用途）が一致する残高レコードを検索
		target_balance_id = None

		if expiry is None and restriction is None:
			# 通常のお金（無制限・無期限）: origin_payment_id が NULL のレコード
			cur.execute("""
				SELECT id FROM t_wallet_balances
				WHERE wallet_id = ? AND origin_payment_id IS NULL
			""", (wallet_id,))
		else:
			# 特殊なお金: 紐付いている t_payments の属性が一致するレコード
			cur.execute("""
				SELECT wb.id 
				FROM t_wallet_balances wb
				JOIN t_payments p ON wb.origin_payment_id = p.id
				WHERE wb.wallet_id = ? 
				AND p.expiry_at IS ? 
				AND p.usage_restriction IS ?
			""", (wallet_id, expiry, restriction))

		row = cur.fetchone()

		if row:
			# A. 既存レコードの更新
			target_balance_id = row[0]

			# 期間・用途がある場合のみ、起源(origin)を今回の最新IDに書き換える
			# (通常のお金は origin=NULL のまま維持)
			if expiry is None and restriction is None:
				sql = "UPDATE t_wallet_balances SET current_amount = current_amount + ?, updated_at = ? WHERE id = ?"
				cur.execute(sql, (amount_delta, now_serial, target_balance_id))
			else:
				sql = "UPDATE t_wallet_balances SET current_amount = current_amount + ?, origin_payment_id = ?, updated_at = ? WHERE id = ?"
				cur.execute(sql, (amount_delta, payment_id, now_serial, target_balance_id))

		else:
			# B. 新規レコードの作成
			origin_val = None if (expiry is None and restriction is None) else payment_id
			cur.execute("""
				INSERT INTO t_wallet_balances (wallet_id, origin_payment_id, current_amount, updated_at)
				VALUES (?, ?, ?, ?)
			""", (wallet_id, origin_val, amount_delta, now_serial))

	def handle_payment(self, trans_id):
		cur = self.db.cursor
		print("\n=== 決済・資金移動入力 ===")

		# 還元計算の期間判定に使う取引日時
		cur.execute("SELECT transaction_at FROM t_transactions WHERE id=?", (trans_id,))
		row = cur.fetchone()
		trans_at = row['transaction_at'] if row else datetime_to_serial(datetime.datetime.now())

		while True:
			# 1. 財布選択
			wallets = self.master_mgr.get_wallets_with_currency()
			print("\n[財布一覧]")
			for i, w in enumerate(wallets):
				print(f"  {i+1}: {w['name']} ({w['currency_name']})")

			sel_idx = get_input("選択 (Enterで終了)", required=False)
			if not sel_idx: break

			w = wallets[int(sel_idx) - 1]
			wallet_id, unit = w['id'], w['display_unit']

			# 2. 今回の移動総額を入力 (支出は正、収入は負)
			amt_in = get_input(f"移動総額 [{unit}] (正:支出, 負:収入)", cast_func=int)
			current_move_amt = -amt_in  # DB上は 資産増(収入)が正 / 資産減(支出)が負

			# --- 相殺処理フェーズ ---
			# 今回の移動と逆の符号を持つ「限定お金」を検索
			search_sign = "> 0" if current_move_amt < 0 else "< 0"
			cur.execute(f"""
				SELECT id, remaining_amount, expiry_at, usage_restriction, transaction_id
				FROM t_payments
				WHERE wallet_id = ? AND remaining_amount {search_sign}
				AND (expiry_at IS NOT NULL OR usage_restriction IS NOT NULL)
				ORDER BY transaction_id ASC
			""", (wallet_id,))
			limited_records = cur.fetchall()

			# 属性（期限・用途）ごとに合算して集計
			groups = {}
			for r in limited_records:
				key = (r['expiry_at'], r['usage_restriction'])
				if key not in groups: groups[key] = {'total': 0, 'items': []}
				groups[key]['total'] += r['remaining_amount']
				groups[key]['items'].append(r)

			# 各属性グループごとに相殺するか順次確認
			for key, group in groups.items():
				exp, restr = key
				attr_str = f"(期限:{format_serial(exp)}, 制限:{restr})"
				total = group['total']

				print(f"\n [{attr_str}] 残高: {abs(total)}{unit}")

				move = get_input(f" この属性からいくら相殺しますか？ (デフォルト:{abs(total)})",
									   required=False, cast_func=int)
				if move is None: move = abs(total)

				if move > 0:
					# 制限付き資産はお金を減る方に動かし、制限付き負債はお金を増やす方に動かす
					move = move if total < 0 else -move
					# 新しい移動レコードの作成 (t_payments) ※相殺は商品代金扱い(MAIN)
					cur.execute("""
						INSERT INTO t_payments (transaction_id, wallet_id, amount, remaining_amount, expiry_at, usage_restriction, payment_type)
						VALUES (?, ?, ?, ?, ?, ?, 'MAIN')
					""", (trans_id, wallet_id, move, total + move, exp, restr))
					new_pay_id = cur.lastrowid
					self.update_balance_snapshot(wallet_id, move, new_pay_id, exp, restr)
					# 支出であれば還元権利を評価
					self.grant_rewards(trans_id, new_pay_id, wallet_id, move, trans_at)
					# 今回の移動総額から相殺分を差し引く
					current_move_amt -= move

			# --- 新規属性付与フェーズ ---
			# 相殺しきれなかった残額がある場合
			if abs(current_move_amt) > 0.0001:
				new_exp, new_restr, rem_val = None, None, 0

				if ask_yes_no(f" {abs(current_move_amt)}{unit} を期間限定または用途制限のお金にしますか？ (y/N)"):
					new_exp_in = get_input("  期限YYYYMMDD (任意)", required=False)
					new_exp = parse_date_input(new_exp_in) if new_exp_in else None
					new_restr = get_input("  用途制限 (任意)", required=False)
					rem_val = current_move_amt # 新規限定お金として残高を保持

				# 資金移動の性質 (t_payments.payment_type)
				print(" 種別: 1:MAIN(商品価格との相殺対象) 2:SUB(付随:ポイント付与等) 3:INDEPENDENT(独立:給与等)")
				pt_in = get_input(" 選択 [def:1]", required=False)
				pay_type = {'2':'SUB', '3':'INDEPENDENT'}.get(pt_in, 'MAIN')
				note = get_input(" 備考(note, 任意)", required=False)

				# 移動レコードの作成
				cur.execute("""
					INSERT INTO t_payments (transaction_id, wallet_id, amount, remaining_amount, expiry_at, usage_restriction, note, payment_type)
					VALUES (?, ?, ?, ?, ?, ?, ?, ?)
				""", (trans_id, wallet_id, current_move_amt, rem_val, new_exp, new_restr, note, pay_type))
				new_pay_id = cur.lastrowid
				self.update_balance_snapshot(wallet_id, current_move_amt, new_pay_id, new_exp, new_restr)
				# 商品代金(MAIN)の支出であれば還元権利を評価
				if pay_type == 'MAIN':
					self.grant_rewards(trans_id, new_pay_id, wallet_id, current_move_amt, trans_at)
		print("\n--- 全ての決済移動（Payment配列）の登録を完了しました ---")

	# ==========================================
	# 還元権利の自動評価 (t_reward_logs への記録)
	# ==========================================

	def grant_rewards(self, trans_id, payment_id, wallet_id, db_amount, trans_at):
		"""
		支出の資金移動 (amount < 0) に対し、ユーザが行使した還元権利を選択してもらう。
		※ 全て行使する前提ではない (クレカは1枚、提示したカードは選んだものだけ)。
		- 候補ルールに付与見込ptを表示し、行使したものを番号選択してもらう
		- 選択されたルールのみ t_reward_logs に記録 (提示しなかった権利は記録されない)
		- ポイントは確定時に t_payments (payment_type='SUB') として付与
		- 累計の基準は「行使ログの付いた支払い」のみ (未行使の支払いは累計に含まない)
		"""
		if db_amount is None or db_amount >= 0: return
		spend = int(-db_amount)
		if spend <= 0: return

		cur = self.db.cursor
		cur.execute("""
			SELECT r.id, r.name, r.target_wallet_id, r.unit_amount, r.grant_amount,
				r.period_type, r.period_start_day, r.max_times_per_period
			FROM m_reward_rules r
			JOIN m_reward_source_wallets s ON s.rule_id = r.id
			WHERE s.source_wallet_id = ?
			ORDER BY r.id
		""", (wallet_id,))
		rules = cur.fetchall()
		if not rules: return

		# 候補の構築 (期間累計ルールで上限に到達しているものは選択肢から除外)
		candidates = []
		for rule in rules:
			ptype = rule['period_type'] or 'TRANSACTION'
			if ptype != 'TRANSACTION' and rule['max_times_per_period']:
				s, e = get_rule_period(ptype, rule['period_start_day'], trans_at)
				cur.execute("""
					SELECT COUNT(*) FROM t_reward_logs rl
					JOIN t_payments p ON rl.payment_id = p.id
					JOIN t_transactions t ON p.transaction_id = t.id
					WHERE rl.rule_id = ? AND p.wallet_id = ? AND p.amount < 0
					AND t.transaction_at BETWEEN ? AND ?
				""", (rule['id'], wallet_id, s, e))
				if cur.fetchone()[0] >= rule['max_times_per_period']:
					print(f" [還元] {rule['name']}: 期間内上限({rule['max_times_per_period']}回)に到達 (行使不可)")
					continue
			pts = self.master_mgr._calc_grant_points(rule['id'], rule, wallet_id, spend, trans_at)
			candidates.append((rule, pts))
		if not candidates: return

		# 行使した権利を選択してもらう (提示しなかったカードは選ばない)
		print(" [還元権利の行使] 行使したものの番号をカンマ区切りで入力 (Enter=行使しない)")
		for i, (rule, pts) in enumerate(candidates):
			print(f"  {i+1}: {rule['name']} (付与見込: {pts}pt)")
		sel = get_input(" 選択", required=False, cast_func=str)
		if not sel: return
		picked = set()
		for tok in sel.replace(",", " ").split():
			if tok.isdigit() and 1 <= int(tok) <= len(candidates):
				picked.add(int(tok))
			else:
				print(f"  無効な番号を無視しました: {tok}")

		# 確定: 行使ログを記録 (0pt含む。199円など0ptの行使も累計の基準になる) してポイント付与
		for i, (rule, pts) in enumerate(candidates):
			if (i + 1) not in picked: continue
			cur.execute("INSERT INTO t_reward_logs (payment_id, rule_id) VALUES (?, ?)", (payment_id, rule['id']))
			print(f" [還元] {rule['name']}: {pts}pt")
			self._grant_point_payment(trans_id, rule['target_wallet_id'], pts, trans_at)

	def _grant_point_payment(self, trans_id, target_wallet_id, pts, trans_at):
		"""付与ポイントを t_payments (SUB) として登録し残高スナップショットへ反映
		※ 付与ポイントに期限を付けたい場合はアプリ側のポリシーとして
		  t_payments.expiry_at を設定すれば良く、スキーマ変更は不要"""
		if not pts or pts <= 0: return
		cur = self.db.cursor
		cur.execute("""
			INSERT INTO t_payments (transaction_id, wallet_id, amount, remaining_amount, payment_type)
			VALUES (?, ?, ?, ?, 'SUB')
		""", (trans_id, target_wallet_id, pts, pts))
		new_pid = cur.lastrowid
		self.update_balance_snapshot(target_wallet_id, pts, new_pid, None, None)

	def _record_payment_and_usage(self, trans_id, wallet_id, db_amount, expiry):
		"""標準的な支出の記録"""
		self.db.cursor.execute("""
			INSERT INTO t_payments (transaction_id, wallet_id, amount, remaining_amount)
			VALUES (?, ?, ?, 0)
		""", (trans_id, wallet_id, db_amount))

	def consume_inventory(self):
		print("\n=== 在庫消費入力 ===")
		ReportManager(self.db).show_inventory()

		# 日時入力
		now_dt = datetime.datetime.now()
		date_prompt = f"消費日時 YYYYMMDDHHMM (Enter: {now_dt.strftime('%Y/%m/%d %H:%M')})"
		date_in = get_input(date_prompt, required=False)
		if date_in and len(date_in) == 12 and date_in.isdigit():
			y, m, d, H, M = int(date_in[:4]), int(date_in[4:6]), int(date_in[6:8]), int(date_in[8:10]), int(date_in[10:])
			consume_serial = datetime_to_serial(datetime.datetime(y, m, d, H, M))
		else:
			consume_serial = datetime_to_serial(now_dt)
		cur = self.db.cursor

		# 食事ログ作成
		cur.execute("INSERT INTO t_meal_logs (eaten_at, note) VALUES (?, '')", (consume_serial,))
		mid = cur.lastrowid

		total_items = 0
		while True:
			iid = get_input("消費する在庫ID (Enter終了)", required=False)
			if not iid: break
			iid = int(iid)

			cur.execute("SELECT current_quantity, detail_id FROM t_inventory WHERE id=?", (iid,))
			row = cur.fetchone()
			if not row:
				print("IDが見つかりません")
				continue

			use = get_input(f"消費量 (残: {row['current_quantity']:g})", cast_func=float)
			if use > row['current_quantity']:
				print("在庫不足です")
				continue

			# 消費タイプ確認 (SQL定義の活用)
			# SELF:食べた, GIFT:譲渡, LOSS:廃棄
			ctype_in = get_input("タイプ (1:食べる, 2:廃棄, 3:譲渡) [def:1]", required=False)
			c_type = {'1':'SELF', '2':'LOSS', '3':'GIFT'}.get(ctype_in, 'SELF')

			cur.execute("INSERT INTO t_meal_details (meal_id, inventory_id, detail_id, amount_consumed, consume_type) VALUES (?,?,?,?,?)",
						(mid, iid, row['detail_id'], use, c_type))

			cur.execute("UPDATE t_inventory SET current_quantity=current_quantity-? WHERE id=?", (use, iid))
			total_items += 1

		if total_items > 0:
			mn = get_input("メニュー名/メモ", required=False)
			if mn:
				cur.execute("UPDATE t_meal_details SET meal_name=? WHERE meal_id=?", (mn, mid))
				cur.execute("UPDATE t_meal_logs SET note=? WHERE id=?", (mn, mid))
			self.db.conn.commit()
			print("消費完了")
		else:
			# 何も消費しなかった場合はログを消す
			cur.execute("DELETE FROM t_meal_logs WHERE id=?", (mid,))
			self.db.conn.commit()
			print("キャンセルしました")

# ==========================================
# 5. Main Loop
# ==========================================
class LifeManagerApp:
	def __init__(self):
		self.db = Database()
		self.master = MasterManager(self.db)
		self.reporter = ReportManager(self.db)
		self.trans = TransactionManager(self.db, self.master)

	def run(self):
		while True:
			print("\n" + "="*36)
			print(" 生活管理 DB System")
			print("="*36)
			print(" [入力]")
			print(" 1. 取引入力 (買物・収入)")
			print(" 2. 在庫消費 (料理・食べる)")
			print(" [一覧]")
			print(" 3. 直近1ヶ月の取引一覧")
			print(" 4. 月指定で取引一覧")
			print(" [レポート]")
			print(" 5. 直近1ヶ月の栄養素 (日別リスト)")
			print(" 6. 月指定で栄養素 (日別リスト)")
			print(" 7. 直近1年の栄養素 (月別平均)")
			print(" 8. 資産・在庫レポート")
			print(" [マスタ]")
			print(" 9. マスタ管理 (通貨/財布/食品/カテゴリ/還元)")
			print(" q. 終了")

			c = input("選択 > ").strip().lower()
			if c == '1': self.trans.create_transaction()
			elif c == '2': self.trans.consume_inventory()
			elif c == '3': self.reporter.show_recent_transactions()
			elif c == '4': self.reporter.show_monthly_transactions()
			elif c == '5': self.reporter.show_recent_month_nutrition()
			elif c == '6': self.reporter.show_monthly_nutrition()
			elif c == '7': self.reporter.show_yearly_nutrition_report()
			elif c == '8':
				self.reporter.show_wallets()
				self.reporter.show_inventory()
			elif c == '9': self.master_menu()
			elif c == 'q':
				self.db.close()
				break

	def master_menu(self):
		m = self.master
		while True:
			print("\n--- マスタ管理 ---")
			print(" 1. 通貨登録 (m_currencies)")
			print(" 2. 通貨・レート一覧 (m_currencies/t_currency_rates)")
			print(" 3. 為替レート登録 (t_currency_rates)")
			print(" 4. 財布登録 (m_wallets)")
			print(" 5. 財布廃止 (closed_at)")
			print(" 6. カテゴリ登録 (m_categories)")
			print(" 7. 食品マスタ登録/編集 (栄養素・味覚含む)")
			print(" 8. 還元ルール登録 (m_reward_rules)")
			print(" 9. 還元ルール一覧 (m_reward_source_wallets)")
			print(" 10. 還元ログ一覧 (t_reward_logs)")
			print(" 11. サンプルデータ投入 (init_setup_sample.sql)")
			print(" Enter: 戻る")
			c = input("選択 > ").strip()
			if not c: break
			if c == '1': m.register_currency()
			elif c == '2': m.show_currencies()
			elif c == '3': m.register_currency_rate()
			elif c == '4': m.register_wallet()
			elif c == '5': m.close_wallet()
			elif c == '6': m.register_category()
			elif c == '7': m.register_or_edit_food_master()
			elif c == '8': m.register_reward_rule()
			elif c == '9': m.show_reward_rules()
			elif c == '10': m.show_reward_logs()
			elif c == '11': self.db.load_sample_data()

if __name__ == "__main__":
	LifeManagerApp().run()
