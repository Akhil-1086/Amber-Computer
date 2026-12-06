create table job(id text primary key, request text, status text,
  plan_version int, lock_owner text, lock_until text);
create table step(id text primary key, job_id text, kind text, record_id text,
  depends_on text, status text, wake_date text, attempts int default 0);
create table action(idem_key text primary key, job_id text, step_id text,
  tool text, payload text, payload_hash text, status text, result text);
create table approval(id text primary key, idem_key text, payload_hash text,
  status text, approver text, reason text, expires text);
create table event(id text primary key, job_id text, type text, source text,
  body text, occurred text, processed int default 0);
create table finding(id text primary key, job_id text, claim text,
  sources text, confidence real, needs_human int);
create table log(seq integer primary key autoincrement, job_id text,
  at text, actor text, what text, detail text);
