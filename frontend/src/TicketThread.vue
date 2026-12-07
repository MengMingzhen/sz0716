<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { CheckCheck, ChevronRight, Clock3, RefreshCw, Send, Ticket } from 'lucide-vue-next'
import { api, dateLabel, fieldName, formatValue, key, kinds, statusOf } from './api'
const props = defineProps({id:{required:true},user:{required:true},inline:Boolean})
const emit = defineEmits(['changed'])
const readReady = ref(false)
const auditLabels = { created:'创建', claim:'领取', message:'留言', close:'结单', approve:'批准', reject:'驳回', payout:'模拟打款' }
const serviceGroups = {hotel:'酒店',transport:'交通与接送',refund:'退款售后',general:'综合服务'}
const ticket = ref(null), root = ref(null), err = ref(''), draft = ref(''), reason = ref(''), working = ref(false)
const pending = ref([]), now = ref(Date.now()), readBusy = new Set()
let active = true, firstLoad = true, refreshVersion = 0, pollTimer, clockTimer, observer
const traveler = computed(() => props.user.role === 'traveler')
const assigned = computed(() => !traveler.value && ticket.value?.staff_id != null && String(ticket.value.staff_id) === String(props.user.id))
const messagesVisible = computed(() => traveler.value || assigned.value)
const canReply = computed(() => ticket.value && ticket.value.status !== 'closed' && (traveler.value || assigned.value))
const canReview = computed(() => assigned.value && ticket.value?.refund?.status === 'pending')
const deadlineMs = computed(() => Date.parse(ticket.value?.refund?.deadline || ''))
const countdown = computed(() => {
  const t = Math.max(0, Math.ceil((deadlineMs.value - now.value)/1000))
  if (!Number.isFinite(t)) return ''
  if (!t) return '已超时，升级人工优先处理'
  return [Math.floor(t/3600),Math.floor(t/60)%60,t%60].map(v => String(v).padStart(2,'0')).join(':')
})
async function load(silent=false) {
  const v = ++refreshVersion
  try {
    const data = await api('/tickets/'+props.id)
    if (!active || v !== refreshVersion) return
    ticket.value = data
    await nextTick()
    connectReads()
    if(firstLoad && assigned.value && ticket.value?.context?.session_id && !ticket.value?.refund)scrollToConversation()
    firstLoad=false
  } catch(e) {
    if (!active || v !== refreshVersion) return
    if ([403,404].includes(e.status)) { ticket.value=null; emit('changed') }
    if (!silent || !ticket.value) err.value=e.message
  }
}
function scrollToConversation(){nextTick(()=>{const panel=root.value?.closest('.desk-content');if(panel)panel.scrollTop=panel.scrollHeight})}
function mine(m) { return m.sender_id != null && String(m.sender_id) === String(props.user.id) }
function humanIncoming(m) {
  return m.sender_id != null && !mine(m) && !m.read_at && (traveler.value || assigned.value)
}
function connectReads() {
  observer?.disconnect()
  if(!traveler.value && !readReady.value)return
  root.value?.querySelectorAll('[data-unread]').forEach(el => observer?.observe(el))
}
function armReads(){if(!readReady.value){readReady.value=true;nextTick(connectReads)}}
async function markVisible(entries) {
  if (!active || (!traveler.value && !readReady.value) || document.visibilityState !== 'visible' || !document.hasFocus()) return
  const ids = []
  for (const e of entries) {
    if (!e.isIntersecting || !e.intersectionRect.height || !e.intersectionRect.width) continue
    const r = e.intersectionRect, el = e.target
    const top = document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)
    const id = Number(el.dataset.unread)
    if (Number.isSafeInteger(id) && el.contains(top) && !readBusy.has(id)) ids.push(id)
  }
  if (!ids.length) return
  ids.forEach(id => readBusy.add(id))
  const ticketId = props.id
  try {
    await api('/tickets/'+ticketId+'/read',{ids})
    if (active && ticketId === props.id) {
      for(const m of (ticket.value?.messages || [])) if (ids.includes(Number(m.id))) m.read_at ||= new Date().toISOString()
      emit('changed')
    }
  } catch { /* The next visible refresh retries the receipt. */ }
  finally { ids.forEach(id => readBusy.delete(id)) }
}
function regainFocus(){ if(document.visibilityState==='visible') { connectReads(); load(true) } }
async function send(message) {
  if (message.sending) return
  message.sending=true; message.error=''
  const ticketId=props.id
  try {
    await api('/tickets/'+ticketId+'/messages',{body:message.body,request_key:message.key})
    pending.value=pending.value.filter(p=>p.key!==message.key)
    if (active && ticketId===props.id) { await load(true); emit('changed') }
  } catch(e) { message.error=e.message }
  finally { message.sending=false }
}
function post() {
  const body=draft.value.trim()
  if (!body || !canReply.value) return
  pending.value.push({key:key(),body,sending:false,error:''}); draft.value=''
  send(pending.value.at(-1))
}
async function action(name,body) {
  if(working.value) return
  working.value=true; err.value=''
  try {
    await api('/tickets/'+props.id+'/'+name,body)
    reason.value=''; await load(); emit('changed')
    if(name==='claim' && ticket.value?.context?.session_id)scrollToConversation()
  } catch(e){ err.value=e.message; await load(true) }
  finally{working.value=false}
}
watch(()=>props.id,()=>{ ticket.value=null; err.value=''; reason.value=''; draft.value=''; pending.value=[]; readReady.value=false; firstLoad=true; load() })
onMounted(()=>{
  observer=new IntersectionObserver(markVisible,{threshold:[0,0.5,1]})
  load()
  pollTimer=setInterval(()=>{if(document.visibilityState==='visible') load(true)},4000)
  clockTimer=setInterval(()=>{now.value=Date.now()},1000)
  window.addEventListener('focus',regainFocus)
  document.addEventListener('visibilitychange',regainFocus)
})
onUnmounted(()=>{active=false;clearInterval(pollTimer);clearInterval(clockTimer);observer?.disconnect();window.removeEventListener('focus',regainFocus);document.removeEventListener('visibilitychange',regainFocus)})
</script>

<template>
  <section ref="root" :class="['ticket-thread',{inline}]">
    <p v-if="err" class="error" role="alert">{{err}}</p>
    <p v-if="!ticket && !err" class="muted">正在读取工单…</p>
    <template v-if="ticket">
      <header class="ticket-header"><div><div class="eyebrow"><Ticket :size="15"/>{{kinds[ticket.kind]||ticket.kind}}工单 <span>{{ticket.ticket_no||'#'+id}}</span></div><h2>{{ticket.title||'服务工单'}}</h2></div><span class="pill">{{statusOf(ticket,traveler)}}</span></header>
      <p v-if="ticket.description" class="preserve">{{ticket.description}}</p>
      <div v-if="assigned && ticket.context?.summary" class="notice"><strong>接待摘要 · {{serviceGroups[ticket.service_group]||'综合服务'}}</strong><p>旅客原话：{{ticket.context.summary.traveler_request}}</p><p v-if="ticket.context.summary.order_no">关联订单：{{ticket.context.summary.order_no}}</p><p>待处理：{{ticket.context.summary.next_step}}</p></div>
      <p v-if="!traveler && ticket.priority==='urgent'" class="error">{{ticket.refund?.escalated?'退款审核已超时，请优先处理。':'紧急：旅客可能已到酒店且无法入住，请优先核实处理。'}}</p>
      <div v-if="ticket.refund" class="refund-panel">
        <h3>退款申请 <small>{{ticket.refund.refund_no}}</small></h3>
        <dl class="fields"><dt>申请金额</dt><dd>¥ {{ticket.refund.amount}}</dd><dt>申请原因</dt><dd>{{ticket.refund.reason}}</dd>
          <template v-if="ticket.refund.status==='pending'"><dt>审核倒计时</dt><dd><Clock3 :size="14"/> {{countdown}} <small>截止 {{dateLabel(ticket.refund.deadline)}}</small></dd></template>
          <template v-if="ticket.refund.coupon_message"><dt>优惠券</dt><dd>{{ticket.refund.coupon_message}}</dd></template>
          <template v-if="ticket.refund.refunded_at"><dt>模拟到账时间</dt><dd>{{dateLabel(ticket.refund.refunded_at)}}</dd></template>
          <template v-if="ticket.refund.review_reason"><dt>审核说明</dt><dd>{{ticket.refund.review_reason}}</dd></template>
        </dl>
      </div>
      <details v-if="assigned && ticket.context" class="details"><summary><ChevronRight :size="15"/>交接上下文</summary><dl class="fields"><template v-for="(v,k) in ticket.context" :key="k"><dt>{{fieldName(k)}}</dt><dd class="preserve">{{formatValue(v)}}</dd></template></dl></details>
      <details v-if="assigned && ticket.audit?.length" class="details"><summary><ChevronRight :size="15"/>处理记录</summary><ol class="audit-list"><li v-for="(a,i) in ticket.audit" :key="i"><small>{{dateLabel(a.created_at)}} · {{a.account_id?'账号 #'+a.account_id:'系统'}}</small><p>{{auditLabels[a.action]||a.action}} · {{a.detail}}</p></li></ol></details>
      <button v-if="!traveler && ticket.status==='open'" class="primary small" :disabled="working" @click="action('claim',{})">领取工单</button>
      <div v-if="canReview" class="review">
        <label>审核说明<input v-model="reason" placeholder="填写审核依据，驳回时必填" maxlength="2000"></label>
        <div class="button-row"><button class="primary small" :disabled="working" @click="action('review',{approve:true,reason:reason.trim()})">批准退款</button><button class="secondary small" :disabled="working||!reason.trim()" @click="action('review',{approve:false,reason:reason.trim()})">驳回申请</button></div>
      </div>
      <div class="thread-section"><h3>{{traveler?'与客服对话':'接管旅客对话'}}</h3><span class="muted mini"><CheckCheck :size="14"/> 双勾表示对方已读</span></div>
      <p v-if="!traveler && !assigned" class="muted">领取后直接进入旅客原对话。</p>
      <div v-if="messagesVisible" class="human-conversation" @pointerdown="armReads" @wheel="armReads">
        <template v-if="assigned && ticket.context?.history?.length">
          <div v-for="(m,index) in ticket.context.history" :key="'history-'+index" :class="['message-wrap',{mine:m.role==='assistant'}]"><div class="msg"><p class="preserve">{{m.text||formatValue(m.object)}}</p><small>{{m.role==='assistant'?'AI 助手 · 历史':'旅客 · 历史'}} <span v-if="m.created_at">{{dateLabel(m.created_at)}}</span></small></div></div>
          <div v-if="ticket.context.traveler_text" class="message-wrap"><div class="msg"><p class="preserve">{{ticket.context.traveler_text}}</p><small>旅客 · 转人工</small></div></div>
        </template>
        <p v-if="!ticket.context?.history?.length && !ticket.messages?.length && !pending.length" class="muted no-messages">等待旅客消息</p>
        <div v-for="m in ticket.messages" :key="m.id" :class="['message-wrap',{mine:mine(m)}]">
          <div :data-unread="humanIncoming(m)?m.id:undefined" class="msg"><p class="preserve">{{m.body}}</p><small>{{mine(m)?'我':(m.sender_id==null?'系统':traveler?'客服':'旅客')}} · {{dateLabel(m.created_at)}} <span v-if="mine(m)" :title="m.read_at?'对方已读':'已发送'">{{m.read_at?'✓✓':'✓'}}</span></small></div>
        </div>
        <div v-for="p in pending" :key="p.key" class="message-wrap mine"><div class="msg"><p class="preserve">{{p.body}}</p><button v-if="p.error" class="text-btn failed" :title="p.error" @click="send(p)">发送失败，可重试 <RefreshCw :size="12"/></button><small v-else>正在发送…</small></div></div>
      </div>
      <form v-if="canReply && messagesVisible" class="thread-composer" @focusin="armReads" @submit.prevent="post"><label class="sr" :for="'reply-'+id">{{traveler?'向客服发送消息':'回复旅客'}}</label><textarea :id="'reply-'+id" v-model="draft" rows="2" :placeholder="traveler?'直接向客服发送消息…':'输入消息，直接回复旅客…'" maxlength="4000"></textarea><button class="primary small" :disabled="!draft.trim()"><Send :size="15"/>发送</button></form>
      <div v-if="assigned && ticket.status!=='closed' && !ticket.refund" class="review"><label>结单说明<input v-model="reason" placeholder="结束对话时填写处理结果" maxlength="2000"></label><button class="secondary small" :disabled="working||!reason.trim()" @click="action('close',{reason:reason.trim()})">完成并结单</button></div>
    </template>
  </section>
</template>
