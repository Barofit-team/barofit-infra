import http from 'k6/http';
import ws from 'k6/ws';
import { check, sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';
const fixture = JSON.parse(open('/credentials/fixture.json'));
const seconds = Number(__ENV.DURATION_SECONDS || 180);
if (!fixture.testAccount || !fixture.accessToken || !fixture.sessionId) throw new Error('Dedicated fixture required');
const base = 'https://api.barofit.cloud';
const beganAt = Date.now();
const sessionIntegrity = new Rate('session_consistency');
const authOK = new Counter('ws_authenticated');
const reconnectOK = new Counter('ws_recovered');
const recovery = new Trend('ws_recovery_ms', true);
const disconnects = new Counter('ws_unexpected_disconnects');
let lostAt = null;
export const options = {
  tags: {scenario_id: 'AVAIL-03', run_id: __ENV.RUN_ID || 'availability', comparison: __ENV.PHASE || 'baseline'},
  scenarios: {
    reads: {executor:'constant-arrival-rate',exec:'readOnly',rate:10,timeUnit:'1s',duration:`${seconds}s`,preAllocatedVUs:3,maxVUs:15,gracefulStop:'10s'},
    sockets: {executor:'constant-vus',exec:'coachingSocket',vus:8,duration:`${seconds}s`,gracefulStop:'10s'},
  },
  summaryTrendStats: ['avg','min','max','p(95)','p(99)'],
  thresholds: {'http_req_failed{scenario:reads}':[{threshold:'rate<0.02',abortOnFail:true,delayAbortEval:'30s'}],session_consistency:['rate==1']},
};
function event(type, details={}) {console.log(JSON.stringify({type,at:new Date().toISOString(),vu:__VU,...details}));}
export function setup() {
  const headers = {Authorization:`Bearer ${fixture.accessToken}`};
  const me = http.get(base+'/api/v1/users/me',{headers,timeout:'10s'});
  if(me.status!==200 || me.json().id!==fixture.userId) throw new Error('Fixture identity validation failed');
  const session = http.get(base+'/api/v1/workout-sessions/'+fixture.sessionId,{headers,timeout:'10s'});
  if(session.status!==200 || session.json().status!=='ACTIVE') throw new Error('Active fixture session required');
}
export function readOnly() {
  const paths=['/api/v1/users/me','/api/v1/routine-templates','/api/v1/workout-sessions/'+fixture.sessionId];
  const path=paths[__ITER % paths.length];
  const response=http.get(base+path,{headers:{Authorization:`Bearer ${fixture.accessToken}`},timeout:'5s',tags:{name:__ITER%3===2?'GET /workout-sessions/:id':`GET ${path}`}});
  check(response,{'HTTP 200':r=>r.status===200});
  if(__ITER%3===2 && response.status===200) {
    const s=response.json();sessionIntegrity.add(s.id===fixture.sessionId && s.status==='ACTIVE' && s.revision===0 && s.sets.length===0);
  }
}
export function coachingSocket() {
  if(lostAt!==null) sleep(15); // Existing React Native foreground retry interval.
  if(Date.now()-beganAt > seconds*1000-1000) { sleep(1); return; }
  let authenticated=false,planned=false;
  const response=ws.connect('wss://api.barofit.cloud/ws/coaching',{},socket=>{
    socket.on('open',()=>socket.send(JSON.stringify({type:'AUTH',accessToken:fixture.accessToken,sessionId:fixture.sessionId})));
    socket.on('message',raw=>{
      let m;try{m=JSON.parse(raw);}catch{return;}
      if(m.type==='AUTH_OK' && !authenticated) {
        authenticated=true;authOK.add(1);
        if(lostAt!==null) {const elapsed=Date.now()-lostAt;recovery.add(elapsed);reconnectOK.add(1);event('ws_recovered',{elapsedMs:elapsed});lostAt=null;}
        else event('ws_initial_authenticated');
      }
    });
    socket.on('close',()=>{if(!planned && Date.now()-beganAt<seconds*1000-1500){if(lostAt===null)lostAt=Date.now();disconnects.add(1);event('ws_disconnected',{authenticated});}});
    socket.on('error',()=>event('ws_transport_error'));
    socket.setInterval(()=>socket.ping(),10000); // Transport heartbeat, no COACH_EVENT / paid model or TTS calls.
    socket.setTimeout(()=>{if(!authenticated)socket.close();},10000);
    socket.setTimeout(()=>{planned=true;socket.close();},Math.max(1000,seconds*1000-(Date.now()-beganAt)));
  });
  if(!response || response.status!==101) {if(lostAt===null)lostAt=Date.now();event('ws_handshake_failed',{status:response?.status||0});}
}
export function handleSummary(data) {
  return {'/results/summary.json':JSON.stringify(data,null,2)};
}
