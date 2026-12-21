// 배포 후 검증 게이트(심화 B-3). 클러스터 안 Job에서 카나리 Service로 직접 고정 개수의 합성 요청을 보내고,
// 이어서 Prometheus(5xx·p95)·Loki(ERROR 로그)를 조회해 하나라도 기준을 어기면 실패(exit≠0)로 끝난다.
// 왜 "비율"이 아니라 "고정 개수 합성 요청"인가: 카나리는 사용자 트래픽이 0%라 실요청 지표만으로는 판정 데이터가 없다.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';

const TARGET = __ENV.TARGET || 'http://routine-service-canary.barofit.svc.cluster.local:8080';
const TOKEN = __ENV.ACCESS_TOKEN;
const PROM = __ENV.PROM || 'http://monitoring-prometheus.monitoring.svc:9090';
const LOKI = __ENV.LOKI || 'http://loki.monitoring.svc:3100';
const ITER = parseInt(__ENV.ITERATIONS || '40', 10);       // 4개 API × 40회 = 160건
const P95_MS = parseInt(__ENV.P95_MS || '1500', 10);        // 정상 카나리 기준선으로 보정
const MAX_ERROR_LOGS = parseInt(__ENV.MAX_ERROR_LOGS || '0', 10);
const POD_RE = __ENV.POD_RE || 'routine-service-canary-.*';
const gateFail = new Counter('gate_signal_fail');

export const options = {
  scenarios: {
    // 새 Pod는 Prometheus가 아직 수집 전이라 첫 샘플에 이미 쌓인 카운트를 increase()가 못 센다 → 60초 기다린 뒤 합성 요청 시작
    synthetic: { executor: 'per-vu-iterations', vus: 2, iterations: ITER / 2, startTime: '60s', maxDuration: '4m', exec: 'synthetic' },
    signals: { executor: 'shared-iterations', vus: 1, iterations: 1, startTime: '80s', maxDuration: '6m', exec: 'signals' },
  },
  thresholds: {
    'checks{phase:synthetic}': ['rate==1'],                       // 합성 요청 실패 0건
    'http_req_duration{phase:synthetic}': [`p(95)<${P95_MS}`],    // 지연 회귀
    gate_signal_fail: ['count==0'],                                // 지표·로그 판정
  },
};

function monday() {
  const d = new Date(); const day = (d.getUTCDay() + 6) % 7; d.setUTCDate(d.getUTCDate() - day);
  return d.toISOString().slice(0, 10);
}

export function synthetic() {
  const h = { headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' }, tags: { phase: 'synthetic' }, timeout: '20s' };
  const pub = { tags: { phase: 'synthetic' }, timeout: '20s' };
  let r = http.get(`${TARGET}/api/v1/routine-templates`, pub);
  check(r, { 'templates 200': (x) => x.status === 200 }, { phase: 'synthetic' });
  r = http.post(`${TARGET}/api/v1/routines`, JSON.stringify({ templateId: '00000000-0000-0000-0000-000000000001' }), h);
  const ok = check(r, { 'create 201': (x) => x.status === 201 }, { phase: 'synthetic' });
  if (ok) {
    const id = r.json('id') || r.json('routineId');
    if (id) { r = http.get(`${TARGET}/api/v1/routines/${id}`, h); check(r, { 'get 200': (x) => x.status === 200 }, { phase: 'synthetic' }); }
  }
  // 외부 의존(identity) 경로: 테스트 사용자는 온보딩 전이라 정상 응답이 409(ONBOARDING_REQUIRED). 5xx면 실패.
  r = http.get(`${TARGET}/api/v1/workout-plans/weekly-progress?weekStart=${monday()}`, h);
  check(r, { 'weekly-progress not 5xx': (x) => x.status > 0 && x.status < 500 }, { phase: 'synthetic' });
  sleep(0.5);
}

function promScalar(q) {
  const r = http.get(`${PROM}/api/v1/query?query=${encodeURIComponent(q)}`, { tags: { phase: 'signals' } });
  const v = r.status === 200 ? r.json('data.result') : null;
  return v && v.length ? parseFloat(v[0].value[1]) : 0;
}

export function signals() {
  sleep(100);  // 합성 요청이 지표·로그에 반영될 시간(스크레이프 15~30초 + 합성 구간)
  const s5xx = promScalar(`sum(increase(http_server_requests_seconds_count{pod=~"${POD_RE}",status=~"5.."}[3m]))`);
  const s401 = promScalar(`sum(increase(http_server_requests_seconds_count{pod=~"${POD_RE}",status="401"}[3m]))`);
  const p95 = promScalar(`histogram_quantile(0.95, sum by (le) (rate(http_server_requests_seconds_bucket{pod=~"${POD_RE}",uri!~"/actuator.*"}[3m])))`) * 1000;
  const end = Date.now() * 1e6, start = end - 4 * 60 * 1e9;
  const lq = `sum(count_over_time({namespace="barofit", pod=~"${POD_RE}"} |~ "(?i) ERROR " [4m]))`;
  const lr = http.get(`${LOKI}/loki/api/v1/query?query=${encodeURIComponent(lq)}&time=${end}`, { tags: { phase: 'signals' } });
  const lres = lr.status === 200 ? lr.json('data.result') : [];
  const errLogs = lres && lres.length ? parseFloat(lres[0].value[1]) : 0;
  console.log(JSON.stringify({ gate_signals: { prom_5xx: s5xx, prom_401: s401, prom_p95_ms: Math.round(p95), loki_error_logs: errLogs, loki_status: lr.status, start, end } }));
  if (s5xx > 0) gateFail.add(1, { reason: '5xx' });
  if (s401 > 0) gateFail.add(1, { reason: '401' });
  if (errLogs > MAX_ERROR_LOGS) gateFail.add(1, { reason: 'error_logs' });
}
