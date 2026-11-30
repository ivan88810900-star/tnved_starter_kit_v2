"""Package a verified local SQLite rehearsal with its exact PDFs and PostgreSQL proposals."""
import argparse
import base64
import hashlib
import json
import zipfile
from pathlib import Path

TABLE_KEYS = {"source_objects":["source_id"],"ingest_runs":["run_id"],"ett_collected_rows":["source_id","row_sha256"],
              "ett_normalization_results":["source_id","raw_row_sha256","parser_version"]}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(obj):
    return base64.b64encode(json.dumps(obj, allow_nan=False, ensure_ascii=False).encode()).decode()


def typed(table, rows):
    for record in rows:
        row = dict(record)
        if table=="ingest_runs":
            for field in ("scope","resume_cursor"):
                row[field]=json.loads(row[field])
        if table=="ett_normalization_results":
            for field in ("is_ambiguous","verified","admitted"):
                if row[field] not in (0,1):
                    raise ValueError(field)
                row[field]=bool(row[field])
        yield row


def build(source_zip, pdfs, out):
    with zipfile.ZipFile(source_zip) as z:
        man=json.loads(z.read("manifest.json"))
        for name,sha in man["sha256"].items():
            if digest(z.read(name))!=sha:
                raise ValueError(name)
        raw=json.loads(z.read("ready.json"))
    files={"ett-staging-slices.zip":source_zip.read_bytes(),"build_delivery.py":Path(__file__).read_bytes()}
    for ch,sha in man["sources"].items():
        pdf=(pdfs/f"chapter-{ch}.pdf").read_bytes()
        if digest(pdf)!=sha:
            raise ValueError(f"official PDF identity changed: {ch}")
        files[f"sources/chapter-{ch}.pdf"]=pdf
    ids=sorted(r["source_id"] for r in raw["source_objects"])
    source_expr="SELECT jsonb_array_elements_text(convert_from(decode('"+encoded(ids)+"','base64'),'UTF8')::jsonb)"
    guard="DO $$ BEGIN IF current_database() <> 'tariff_staging' THEN RAISE EXCEPTION 'unexpected database'; END IF; END $$;"
    snap=["\\set ON_ERROR_STOP on","BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",guard,"SET LOCAL statement_timeout = '30s';",
          "SELECT table_name,column_name,data_type,is_nullable FROM information_schema.columns WHERE table_schema='tariff_ingest' AND table_name IN ('"+"','".join(TABLE_KEYS)+"') ORDER BY table_name,ordinal_position;",
          "SELECT c.relname,k.conname,pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='tariff_ingest' AND c.relname IN ('"+"','".join(TABLE_KEYS)+"') ORDER BY 1,2;",
          "SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity,(SELECT count(*) FROM pg_trigger t WHERE t.tgrelid=c.oid AND NOT t.tgisinternal) AS custom_triggers FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='tariff_ingest' AND c.relname IN ('"+"','".join(TABLE_KEYS)+"') ORDER BY 1;"]
    for table in TABLE_KEYS:
        snap.append(f"SELECT '{table}' AS relation,source_id,count(*) AS existing FROM tariff_ingest.{table} WHERE source_id IN ({source_expr}) GROUP BY source_id ORDER BY source_id;")
    # Report only aggregate counts. Full records in the candidate are public tariff rows.
    # No unrelated rows, object keys, or database payloads are returned from this query.
    alternatives = {"source_objects":[["object_bucket","object_key"]], "ingest_runs":[],
                    "ett_collected_rows":[["source_id","hs_code"]],
                    "ett_normalization_results":[["source_id","ordinal","parser_version"],["result_sha256"]]}
    def equal_columns(keys):
        return " AND ".join(f"a.{key}=i.{key}" for key in keys)
    for table, primary in TABLE_KEYS.items():
        relation = "tariff_ingest." + table
        rows = list(typed(table,raw[table]))
        cte = f"WITH incoming AS (SELECT * FROM jsonb_populate_recordset(NULL::{relation},convert_from(decode('{encoded(rows)}','base64'),'UTF8')::jsonb)) "
        conditions = [equal_columns(primary)] + [equal_columns(keys) for keys in alternatives[table]]
        any_key = " OR ".join("("+test+")" for test in conditions)
        exact = f"EXISTS(SELECT FROM {relation} a WHERE {conditions[0]} AND to_jsonb(a)=to_jsonb(i))"
        conflict = f"EXISTS(SELECT FROM {relation} a WHERE ({any_key}) AND to_jsonb(a) IS DISTINCT FROM to_jsonb(i))"
        missing = f"NOT EXISTS(SELECT FROM {relation} a WHERE {any_key})"
        snap.append(cte+f"SELECT '{table}' AS relation,count(*) AS incoming,count(*) FILTER (WHERE {exact}) AS identical,count(*) FILTER (WHERE {conflict}) AS conflicting,count(*) FILTER (WHERE {missing}) AS missing FROM incoming i;")
    snap.insert(3,"SET LOCAL TIME ZONE 'UTC';")
    for table, primary in TABLE_KEYS.items():
        relation = "tariff_ingest." + table
        rows = list(typed(table,raw[table]))
        cte = f"WITH incoming AS (SELECT * FROM jsonb_populate_recordset(NULL::{relation},convert_from(decode('{encoded(rows)}','base64'),'UTF8')::jsonb)) "
        snap.append(cte+f"SELECT '{table}' AS relation,count(*) AS extra_rows_same_source FROM {relation} a WHERE EXISTS(SELECT FROM incoming i WHERE i.source_id=a.source_id) AND NOT EXISTS(SELECT FROM incoming i WHERE {equal_columns(primary)});")
    snap.append("COMMIT;")
    files["proposal/fresh-snapshot-read-only.sql"]=("\n".join(snap)+"\n").encode()
    sql=["\\set ON_ERROR_STOP on","BEGIN ISOLATION LEVEL SERIALIZABLE;", guard,
         "SET LOCAL lock_timeout = '5s';","SET LOCAL statement_timeout = '60s';",
         "LOCK TABLE "+", ".join("tariff_ingest."+t for t in TABLE_KEYS)+" IN SHARE ROW EXCLUSIVE MODE;"]
    sql.insert(3,"SET LOCAL TIME ZONE 'UTC';")
    for table,key in TABLE_KEYS.items():
        rows=list(typed(table,raw[table]))
        cols=sorted(rows[0]); columns=",".join(cols)
        if not all(set(r)==set(cols) for r in rows):raise ValueError(table)
        relation="tariff_ingest."+table
        tmp="incoming_"+table
        cond=" AND ".join(f"a.{k}=i.{k}" for k in key)
        alternate_checks = [
            f"DO $$ BEGIN IF EXISTS(SELECT FROM {tmp} i JOIN {relation} a ON {equal_columns(alt)} WHERE to_jsonb(a) IS DISTINCT FROM to_jsonb(i)) THEN RAISE EXCEPTION 'conflict on {table} ({','.join(alt)})'; END IF; END $$;"
            for alt in alternatives[table]
        ]
        sql.extend([f"DO $$ BEGIN IF (SELECT array_agg(attname::text ORDER BY attname) FROM pg_attribute WHERE attrelid='{relation}'::regclass AND attnum>0 AND NOT attisdropped) IS DISTINCT FROM ARRAY['"+"','".join(cols)+"']::text[] THEN RAISE EXCEPTION 'unexpected columns'; END IF; END $$;",
            f"CREATE TEMP TABLE {tmp} ON COMMIT DROP AS SELECT * FROM jsonb_populate_recordset(NULL::{relation},convert_from(decode('{encoded(rows)}','base64'),'UTF8')::jsonb);",
            f"DO $$ BEGIN IF (SELECT count(*) FROM {tmp}) <> {len(rows)} OR EXISTS(SELECT FROM {tmp} GROUP BY "+",".join(key)+f" HAVING count(*)>1) THEN RAISE EXCEPTION 'invalid batch'; END IF; IF EXISTS(SELECT FROM {tmp} i JOIN {relation} a ON {cond} WHERE to_jsonb(a) IS DISTINCT FROM to_jsonb(i)) THEN RAISE EXCEPTION 'conflicting existing {table}'; END IF; END $$;",
            *alternate_checks,
            f"DO $$ BEGIN IF EXISTS(SELECT FROM {relation} a WHERE EXISTS(SELECT FROM {tmp} i WHERE a.source_id=i.source_id) AND NOT EXISTS(SELECT FROM {tmp} i WHERE {cond})) THEN RAISE EXCEPTION 'unexpected existing rows for candidate source in {table}'; END IF; END $$;",
            f"INSERT INTO {relation} ({columns}) SELECT "+",".join("i."+c for c in cols)+f" FROM {tmp} i WHERE NOT EXISTS(SELECT FROM {relation} a WHERE {cond});",
            f"DO $$ BEGIN IF EXISTS(SELECT FROM {tmp} i WHERE NOT EXISTS(SELECT FROM {relation} a WHERE {cond} AND to_jsonb(a)=to_jsonb(i))) THEN RAISE EXCEPTION 'readback mismatch in {table}'; END IF; END $$;"])
    sql.append("ROLLBACK;")
    files["proposal/rehearsal-rollback.sql"]=("\n".join(sql)+"\n").encode()
    files["README_RU.md"] = (
        "# Массовая поставка ЕТТ для технического staging\n\n"
        f"В архиве {man['input_rows']} товарных строк и {len(man['sources'])} официальных PDF. "
        "Назначение — существующие четыре таблицы tariff_ingest в тарифной staging-БД. Все данные UNVERIFIED.\n\n"
        "Вложенный архив содержит исходные SQLite, ready.json, SHA-256 всех объектов и проверенные хеши повторного чтения. "
        "В source-ordinal-crosswalk.json для проецируемых частей указаны исходные и конечные идентификаторы. "
        "Источник, run_id, сырой хеш и все товарные поля сохраняются. Глобальная нумерация и новая версия технического результата отделены от неизменных частей.\n\n"
        "Для локального повтора распакуйте вложенный архив в новую папку. Из manifest.input_parts составьте JSON-список объектов chapter, sha256, path "
        "(path указывает на извлечённый parts/глава/имя). Выполните python assemble.py <индекс.json> <новый.zip> --source-ordinals. "
        "Сверьте SHA архива, crosswalk и ready.json. Проверка включает существующий первичный ключ с отличающимся значением, полный откат при прерывании, повтор с нулём вставок, восстановление из копии и повторное чтение всех четырёх таблиц.\n\n"
        "Отдельный fresh-snapshot-read-only.sql перечисляет только схемы четырёх таблиц и возвращает агрегированные числа. "
        "Сравниваются первичные и альтернативные ключи, полное содержимое и посторонние строки того же источника. "
        "Историческая квитанция содержала 619 строк в главах 01 и 29. Текущая партия охватывает 30–54. Для текущей цели срез не выполнялся.\n\n"
        "После отдельного решения владельца сверить точную базу, схему, ограничения, права, триггеры, RLS и результаты свежего SQL-среза. "
        "Проверить хранение и readback исходных объектов по SHA. Снять согласованную резервную копию четырёх таблиц со схемой, "
        "восстановить её в отдельной PostgreSQL, сопоставить ключи, содержимое и хеши с базовой линией. До записи — независимая проверка точного кандидата. "
        "На восстановленной копии выполнить rehearsal-rollback.sql. В предложении все вставки одной транзакцией и завершаются ROLLBACK. "
        "Для записи понадобится отдельный согласованный SHA транзакции с COMMIT, затем новое чтение, сопоставление и ноль вставок при повторе. "
        "При неизвестном исходе транзакции проверить фактические строки и безопасно повторить всю партию. При необходимости восстановления после commit "
        "сначала восстановить backup в изоляции и согласовать возврат без потери последующих чужих записей. DB HOLD сохраняется.\n"
    ).encode()
    index={"files":{n:digest(v) for n,v in files.items()},"input_rows":man["input_rows"],"pdfs":len(man["sources"]),
           "compatible":man["compatible_counts"],"quarantined":man["quarantine"],"persistent_read":False,"persistent_write":False}
    files["MANIFEST.json"]=json.dumps(index,indent=2,ensure_ascii=False).encode()
    with zipfile.ZipFile(out,"x") as z:
        for n,v in sorted(files.items()):
            z.writestr(zipfile.ZipInfo(n),v,compress_type=zipfile.ZIP_DEFLATED)
    print(digest(out.read_bytes()),out.stat().st_size)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for arg in ("source_zip","pdfs","output"):p.add_argument(arg,type=Path)
    a=p.parse_args()
    build(a.source_zip,a.pdfs,a.output)
