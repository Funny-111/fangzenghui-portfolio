-- Runs against the isolated demo database. Everything rolls back.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO saas_tenants(id,name,model_allowed,available,reserved)
VALUES(repeat('a',32),'RLS test A',false,1000,0),(repeat('b',32),'RLS test B',false,1000,0);
INSERT INTO saas_documents(id,tenant_id,name,suffix,digest,state,error,created)
VALUES(repeat('a',32),repeat('a',32),'test-A','.txt',repeat('a',64),'ready','',0),
      (repeat('b',32),repeat('b',32),'test-B','.txt',repeat('b',64),'ready','',0);
SET LOCAL ROLE saas_web;
SELECT set_config('app.tenant_id',repeat('a',32),true);
DO $$
DECLARE n integer;
BEGIN
  SELECT count(*) INTO n FROM saas_documents WHERE id IN (repeat('a',32),repeat('b',32));
  IF n <> 1 THEN RAISE EXCEPTION 'Tenant RLS read failed'; END IF;
  BEGIN
    INSERT INTO saas_documents(id,tenant_id,name,suffix,digest,state,error,created)
    VALUES(repeat('c',32),repeat('b',32),'cross-tenant','.txt',repeat('c',64),'ready','',0);
    RAISE EXCEPTION 'Tenant RLS write failed';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO saas_chunks(id,tenant_id,document_id,position,content)
    VALUES(repeat('c',32),repeat('a',32),repeat('b',32),0,'cross-tenant link');
    RAISE EXCEPTION 'Composite FK failed';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
END $$;
SELECT set_config('app.tenant_id','',true);
DO $$
BEGIN
  IF EXISTS(SELECT 1 FROM saas_documents) THEN RAISE EXCEPTION 'Missing scope must deny access'; END IF;
END $$;
RESET ROLE;
ROLLBACK;
SELECT 'PASS: scoped read, denied write, composite FK, missing-scope denial' AS verification;
