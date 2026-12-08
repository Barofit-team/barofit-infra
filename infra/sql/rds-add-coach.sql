-- 기존 운영 RDS 증분 적용(1회 실행): coach 전용 계정 + coach 스키마 추가
-- 마스터 계정(postgres)으로 barofit DB에 접속해 실행한다. 비밀번호는 파일에 넣지 않고 psql 변수로 주입한다.
--
--   psql -h <RDS_HOST> -U postgres -d barofit \
--     -v coach_pw="'...'" \
--     -f infra/sql/rds-add-coach.sql
--
-- 타 서비스 스키마에는 USAGE 권한이 없어 DB 레벨에서 도메인 격리가 유지된다.

CREATE ROLE coach_user LOGIN PASSWORD :coach_pw;

-- PostgreSQL 16(RDS rds_superuser)에서는 AUTHORIZATION 지정 전 임시 멤버십 부여 필요
GRANT coach_user TO CURRENT_USER;
CREATE SCHEMA IF NOT EXISTS coach AUTHORIZATION coach_user;
REVOKE coach_user FROM CURRENT_USER;

GRANT CONNECT ON DATABASE barofit TO coach_user;

-- search_path를 coach 스키마로 고정
ALTER ROLE coach_user SET search_path TO coach;
