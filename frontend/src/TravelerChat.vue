<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { ArrowUp, CalendarDays, Check, ChevronDown, ChevronRight, CircleHelp, ClipboardList, Compass, Hotel, Layers3, List, MapPin, MessageCircle, MessagesSquare, Paperclip, Plus, RotateCw, Ticket, TrainFront, X } from 'lucide-vue-next'
import { api, chatTurn, dateLabel, fieldName, formatValue, key, rows, types } from './api'
const props=defineProps({user:{required:true}})
const sessions=ref([]), current=ref(null), turns=ref([]), state=ref({}), text=ref(''), pending=ref(null), busy=ref(false), error=ref('')
const streaming=ref(true), showState=ref(false), historyOpen=ref(false), scrollBox=ref(null), attachType=ref(''), attachment=ref(null)
const orders=ref([]), order=ref(''), product=ref(''), kind=ref('hotel'), date=ref(''), checkOut=ref('')
const humanTicket=ref(null), humanPending=ref([]), loadingOrders=ref(false)
const active=computed(()=>state.value?.active)
const humanTicketId=computed(()=>state.value?.context?.handoff_ticket_id)
const withHuman=computed(()=>!!humanTicketId.value && humanTicket.value?.status!=='closed')
const currentTitle=computed(()=>sessions.value.find(s=>s.id===current.value)?.title || '新对话')
const lastCard=computed(()=>turns.value.findLastIndex(m=>m.card))
const suggestions=[
  {icon:Hotel,name:'查询酒店',text:'三亚有哪些五星级度假酒店？'},
  {icon:CalendarDays,name:'查看行程',text:'下周一我有什么安排？'},
  {icon:Ticket,name:'申请退款',text:'我要申请退款'},
  {icon:ClipboardList,name:'办理售后',text:'我要提交售后工单'},
]
let loadVersion=0, alive=true, pollTimer, readObserver
const readBusy=new Set()
function scrollEnd(){nextTick(()=>{if(scrollBox.value)scrollBox.value.scrollTop=scrollBox.value.scrollHeight})}
async function refreshSessions(){const data=await api('/sessions');if(alive)sessions.value=rows(data)}
function humanIncoming(m){return m.ticket_message_id && m.sender_id!=null && String(m.sender_id)!==String(props.user.id) && !m.read_at}
function connectHumanReads(){readObserver?.disconnect();scrollBox.value?.querySelectorAll('[data-human-unread]').forEach(el=>readObserver?.observe(el))}
async function markHumanRead(entries){
  if(document.hidden||!document.hasFocus()||!humanTicketId.value)return
  const ids=[]
  for(const entry of entries){
    if(!entry.isIntersecting||!entry.intersectionRect.height||!entry.intersectionRect.width)continue
    const r=entry.intersectionRect, top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)
    const id=Number(entry.target.dataset.humanUnread)
    if(Number.isSafeInteger(id)&&entry.target.contains(top)&&!readBusy.has(id))ids.push(id)
  }
  if(!ids.length)return
  ids.forEach(id=>readBusy.add(id))
  const ticketId=humanTicketId.value
  try{
    await api('/tickets/'+ticketId+'/read',{ids})
    if(alive&&ticketId===humanTicketId.value){for(const m of turns.value)if(ids.includes(Number(m.ticket_message_id)))m.read_at ||= new Date().toISOString();await nextTick();connectHumanReads()}
  }catch(e){error.value=e.message}
  finally{ids.forEach(id=>readBusy.delete(id))}
}
async function history(id, silent=false) {
  const v=++loadVersion
  const data=await api('/sessions/'+id)
  if(!alive||v!==loadVersion)return
  const nearEnd=!silent||!scrollBox.value||scrollBox.value.scrollTop+scrollBox.value.clientHeight>=scrollBox.value.scrollHeight-60
  const keepHuman=id===current.value && humanTicket.value?.id===data.state?.context?.handoff_ticket_id
  current.value=data.id;turns.value=data.messages||[];state.value=data.state||{}
  if(!keepHuman)humanTicket.value=null
  if(humanTicketId.value){
    try{
      const ticket=await api('/tickets/'+humanTicketId.value)
      if(!alive||v!==loadVersion)return
      humanTicket.value=ticket
      humanPending.value=humanPending.value.filter(p=>!(ticket.messages||[]).some(m=>m.request_key===p.key && String(m.sender_id)===String(props.user.id)))
      turns.value=[...turns.value,...(ticket.messages||[]).map(m=>({
        id:'human-'+m.id,role:String(m.sender_id)===String(props.user.id)?'user':'staff',
        text:m.body,created_at:m.created_at,read_at:m.read_at,sender_id:m.sender_id,ticket_message_id:m.id,
      }))].sort((a,b)=>String(a.created_at).replace(' ','T').localeCompare(String(b.created_at).replace(' ','T')))
    }catch(e){if(!silent)error.value='人工消息读取失败：'+e.message}
  }
  if(nearEnd)scrollEnd()
  await nextTick();connectHumanReads()
}
async function choose(id) {
  if(busy.value)return
  busy.value=true;error.value='';historyOpen.value=false
  try {await history(id);pending.value=null;humanPending.value=[];text.value='';attachment.value=null;attachType.value=''}
  catch(e){error.value=e.message}finally{busy.value=false}
}
async function create() {
  const data=await api('/sessions',{})
  current.value=data.id;turns.value=data.messages||[];state.value=data.state||{};humanTicket.value=null
  sessions.value=[data,...sessions.value.filter(s=>s.id!==data.id)]
  return data.id
}
async function newSession() {
  if(busy.value)return
  busy.value=true;error.value=''
  try {await create();pending.value=null;humanPending.value=[];text.value='';attachment.value=null;attachType.value='';historyOpen.value=false}
  catch(e){error.value=e.message}finally{busy.value=false}
}
async function send(value=text.value, options={}) {
  if(busy.value||pending.value)return
  const object=options.object??attachment.value
  if(!value.trim()&&!object)return
  if(withHuman.value && !options.token){
    const body=[value.trim(),object?objectName(object):''].filter(Boolean).join('\n')
    const message={key:key(),body,sending:false,error:''}
    humanPending.value.push(message)
    text.value='';attachment.value=null;attachType.value=''
    await deliverHuman(message)
    return
  }
  pending.value={payload:{text:value.trim(),...(object?{object}:{}),...(options.token?{confirm_token:options.token}:{}),request_key:key(),stream:streaming.value},partial:'',error:''}
  text.value='';attachment.value=null;attachType.value=''
  await deliver()
}
async function deliverHuman(message){
  if(message.sending)return
  message.sending=true;message.error=''
  const ticketId=humanTicketId.value, sessionId=current.value
  try{
    await api('/tickets/'+ticketId+'/messages',{body:message.body,request_key:message.key})
    humanPending.value=humanPending.value.filter(p=>p.key!==message.key)
    if(alive&&sessionId===current.value)await history(sessionId)
  }catch(e){message.error=e.message}
  finally{message.sending=false}
}
async function deliver() {
  if(busy.value || !pending.value)return
  busy.value=true;error.value=''
  const p=pending.value
  p.partial='';p.error=''
  try {
    const id=current.value||await create()
    scrollEnd()
    const answer=await chatTurn('/sessions/'+id+'/messages',p.payload,chunk=>{p.partial+=chunk;scrollEnd()})
    if(!alive)return
    turns.value.push({role:'user',text:p.payload.text,object:p.payload.object},{...answer,role:'assistant'})
    state.value=answer.state||{};pending.value=null;scrollEnd()
    try {await history(id);await refreshSessions()}catch(e){error.value='回复已收到，历史同步失败。'+e.message}
  }catch(e){
    p.error=e.message
    if(current.value){
      try{
        await history(current.value,true)
        if(withHuman.value){
          if(!turns.value.some(m=>m.role==='user'&&m.text===p.payload.text))text.value ||= p.payload.text
          pending.value=null
          error.value='已转人工，请在当前对话框继续发送消息。'
        }
      }catch{ /* Preserve the original message for retry if history is unavailable. */ }
    }
    scrollEnd()
  }finally{busy.value=false}
}
onMounted(async()=>{
  readObserver=new IntersectionObserver(markHumanRead,{root:scrollBox.value,threshold:[0,0.5,1]})
  pollTimer=setInterval(()=>{if(alive&&!document.hidden&&!busy.value&&!pending.value&&humanTicketId.value&&current.value)history(current.value,true).catch(e=>{error.value=e.message})},4000)
  busy.value=true
  try{await refreshSessions();if(sessions.value.length)await history(sessions.value[0].id)}
  catch(e){error.value=e.message}finally{busy.value=false}
})
onUnmounted(()=>{alive=false;loadVersion++;clearInterval(pollTimer);readObserver?.disconnect()})
async function openObject(type) {
  attachType.value=type;error.value=''
  if(type!=='order')return
  loadingOrders.value=true
  try{orders.value=rows(await api('/orders'));order.value=orders.value[0]?.order_no||''}
  catch(e){error.value=e.message}finally{loadingOrders.value=false}
}
function attach() {
  if(attachType.value==='order'){
    if(!order.value)return
    attachment.value={type:'order',order_no:order.value}
  } else {
    if(!/^\d+$/.test(product.value)||Number(product.value)<1)return
    attachment.value={type:'product',kind:kind.value,id:Number(product.value),...(date.value?{date:date.value}:{}),...(kind.value==='hotel'&&checkOut.value?{check_out:checkOut.value}:{})}
  }
  attachType.value=''
}
function objectName(obj) {
  if(obj.type==='order')return '订单 · '+(obj.order_no||obj.id)
  if(obj.type==='refund_item')return '退款明细 · '+obj.id
  return (types[obj.kind]||'产品')+' · '+obj.id+(obj.date?' · '+obj.date:'')
}
function onKey(e){
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing && e.keyCode!==229){e.preventDefault();send()}
}
</script>
<template>
  <main class="chat layout">
    <aside :class="['sidebar chat-history',{opened:historyOpen}]">
      <div class="section-title"><h1>会话记录</h1><MessagesSquare :size="18"/></div>
      <button class="primary new-chat" :disabled="busy" @click="newSession"><Plus :size="17"/>新建对话</button>
      <p v-if="!sessions.length" class="muted empty-small">开始咨询后，可在这里查看历史。</p>
      <button v-for="s in sessions" :key="s.id" :class="['list-item',{selected:current===s.id}]" :disabled="busy" @click="choose(s.id)">
        <span class="list-title"><MessageCircle :size="16"/>{{s.title||'新对话'}}</span><span class="subline">{{dateLabel(s.updated_at||s.created_at)}}</span>
      </button>
    </aside>
    <section class="chat-main">
      <header class="chat-header"><div><button class="icon-button mobile-history" aria-label="切换会话记录" @click="historyOpen=!historyOpen"><List :size="19"/></button><h2>{{currentTitle}}</h2></div><button class="secondary small" :aria-expanded="showState" @click="showState=!showState"><Layers3 :size="15"/>会话状态<ChevronDown :size="13"/></button></header>
      <aside v-if="showState" class="state-view"><strong>{{active?.title || active?.kind || '当前没有在办流程'}}</strong><dl v-if="active?.slots" class="fields"><template v-for="(v,k) in active.slots" :key="k"><dt>{{fieldName(k)}}</dt><dd>{{formatValue(v)}}</dd></template></dl><p v-if="active?.waiting" class="muted">等待填写 · {{fieldName(active.waiting)}}</p></aside>
      <div ref="scrollBox" class="chat-scroll">
        <div v-if="!turns.length && !pending" class="welcome">
          <div class="welcome-photo"></div><div class="welcome-info"><i class="assistant-logo"><Compass :size="28"/></i><h1>今天的旅程，需要什么帮助？</h1><p>查询产品与行程，或办理订单售后。</p></div>
          <div class="suggestions"><button v-for="s in suggestions" :key="s.name" :disabled="busy" @click="send(s.text)"><component :is="s.icon" :size="17"/>{{s.name}}<ChevronRight :size="14"/></button></div>
        </div>
        <div class="turns">
          <article v-for="(m,index) in turns" :key="m.id??index" :class="['turn',{outgoing:m.role==='user'}]">
            <span class="turn-meta">{{m.role==='user'?'我':m.role==='assistant'?'旅途助手':m.role==='staff'?'人工客服':'服务通知'}} <small>{{dateLabel(m.created_at)}}</small></span>
            <div v-if="m.text||m.object" class="bubble" :data-human-unread="humanIncoming(m)?m.ticket_message_id:undefined"><p v-if="m.text" class="preserve">{{m.text}}</p><span v-if="m.object" class="obj-tag"><Paperclip :size="13"/>{{objectName(m.object)}}</span><small v-if="m.ticket_message_id && m.role==='user'" :title="m.read_at?'客服已读':'已发送'">{{m.read_at?'✓✓':'✓'}}</small></div>
            <section v-if="m.card" class="action-card"><h3><ClipboardList :size="17"/>{{m.card.title||'请确认'}}</h3>
              <dl v-if="m.card.fields" class="fields"><template v-for="f in m.card.fields" :key="f.label"><dt>{{f.label}}</dt><dd>{{formatValue(f.value)}}</dd></template></dl>
              <template v-if="m.card.type==='confirm' && active?.waiting==='confirmation' && m.card.token===active.token"><div class="button-row"><button class="primary small" :disabled="busy||!!pending" @click="send('确认提交',{token:m.card.token})"><Check :size="14"/>确认提交</button><button v-if="active.kind==='refund'" class="secondary small" :disabled="busy||!!pending" @click="send('修改退款原因')">修改原因</button><button v-if="active.kind==='refund'" class="secondary small" :disabled="busy||!!pending" @click="send('修改申请金额')">修改金额</button><button class="text-btn" :disabled="busy||!!pending" @click="send('取消这次申请')">取消申请</button></div></template>
              <button v-for="it in m.card.items || []" :key="it.item_id" class="item-choice" :disabled="busy||!!pending||index!==lastCard||active?.waiting!=='item_id'" @click="send('',{object:{type:'refund_item',id:it.item_id}})">{{it.name}} · 可退 ¥{{it.remaining}}<ChevronRight :size="15"/></button>
            </section>
            <details v-if="m.sources?.length||m.evidence?.length" class="details evidence"><summary>查看回复依据</summary><p class="preserve">{{formatValue(m.sources||m.evidence)}}</p></details>
          </article>
          <template v-if="pending"><article class="turn outgoing"><span class="turn-meta">我</span><div class="bubble"><p class="preserve">{{pending.payload.text}}</p><span v-if="pending.payload.object" class="obj-tag">{{objectName(pending.payload.object)}}</span></div></article>
          <article class="turn"><span class="turn-meta">旅途助手</span><div class="bubble"><p class="preserve">{{pending.partial || (pending.error?'本轮回复未完成。':'正在处理您的请求…')}}</p><p v-if="pending.error" class="error">{{pending.error}}</p><button v-if="pending.error" class="text-btn" @click="deliver"><RotateCw :size="13"/>重试本次消息</button></div></article></template>
          <article v-for="p in humanPending" :key="p.key" class="turn outgoing"><span class="turn-meta">我</span><div class="bubble"><p class="preserve">{{p.body}}</p><button v-if="p.error" class="text-btn failed" :title="p.error" @click="deliverHuman(p)">发送失败，可重试 <RotateCw :size="13"/></button><small v-else>正在发送…</small></div></article>
        </div>
      </div>
      <div class="composer-area">
        <p v-if="error" class="error" role="alert">{{error}}</p>
        <p v-if="withHuman" class="muted mini">{{humanTicket?.status==='claimed'?'正在与人工客服对话':'已转人工，等待客服领取。您可以继续发送消息。'}}</p>
        <p v-else-if="humanTicketId && humanTicket?.status==='closed'" class="muted mini">人工会话已结束，可以继续咨询旅途助手。</p>
        <form v-if="attachType" class="attachment-form" @submit.prevent="attach"><div class="section-title"><h3>选择{{attachType==='order'?'订单':'产品'}}</h3><button type="button" class="icon-button" aria-label="关闭选择" @click="attachType=''"><X :size="15"/></button></div>
          <template v-if="attachType==='order'"><label>我的订单<select v-model="order" required><option v-if="!orders.length" value="">{{loadingOrders?'正在读取…':'暂无可选订单'}}</option><option v-for="o in orders" :key="o.id" :value="o.order_no">{{o.name||'订单'}} · {{o.order_no}}</option></select></label></template>
          <div v-else class="form-grid"><label>产品类型<select v-model="kind"><option v-for="(n,k) in types" :key="k" :value="k">{{n}}</option></select></label><label>产品 ID<input v-model="product" type="text" inputmode="numeric" pattern="[1-9][0-9]*" placeholder="业务数据中的编号" required></label><label>{{kind==='hotel'?'入住日期':'出行日期'}}（选填）<input v-model="date" type="date"></label><label v-if="kind==='hotel'">退房日期（选填）<input v-model="checkOut" type="date" :min="date"></label></div>
          <button class="secondary small" :disabled="attachType==='order'&&!order">附到消息</button>
        </form>
        <div class="chat-input"><div v-if="attachment" class="obj-tag"><Paperclip :size="13"/>{{objectName(attachment)}} <button class="icon-button" aria-label="移除附件" @click="attachment=null"><X :size="13"/></button></div>
          <textarea v-model="text" aria-label="咨询内容" rows="2" :placeholder="withHuman?'直接向人工客服发送消息…':'输入想咨询的问题…'" maxlength="4000" @keydown="onKey"></textarea>
          <div class="composer-tools"><div><button class="text-btn" :disabled="busy||!!pending" @click="openObject('order')"><Ticket :size="16"/>订单</button><button class="text-btn" :disabled="busy||!!pending" @click="openObject('product')"><MapPin :size="16"/>产品</button></div><div><label v-if="!withHuman" class="switch-label" title="完整答复生成后逐字显示"><input type="checkbox" v-model="streaming">逐字显示</label><button class="send-btn" :disabled="busy||!!pending||(!text.trim()&&!attachment)" aria-label="发送消息" title="发送消息" @click="send()"><ArrowUp :size="20"/></button></div></div>
        </div>
      </div>
    </section>
  </main>
</template>
