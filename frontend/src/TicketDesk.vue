<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Check, ClipboardList, Inbox, ListFilter, RotateCw } from 'lucide-vue-next'
import { api, dateLabel, kinds, rows, statusOf } from './api'
import TicketThread from './TicketThread.vue'
const props=defineProps({user:{required:true}})
const items=ref([]), id=ref(null), error=ref(''), loading=ref(true), filter=ref('all')
const traveler=computed(()=>props.user.role==='traveler')
const serviceGroups={hotel:'酒店',transport:'交通与接送',refund:'退款售后',general:'综合服务'}
const list=computed(()=>items.value.filter(t=>filter.value==='all' || (filter.value==='mine' ? String(t.staff_id)===String(props.user.id) : filter.value==='unread'? t.unread_count>0 : t.status===filter.value)))
let timer, generation=0
async function load() {
  const version=++generation
  try {
    const data=await api('/tickets')
    if(version!==generation)return
    items.value=rows(data); error.value=''
    if(id.value && !items.value.some(t=>t.id===id.value)) id.value=null
  } catch(e){ if(version===generation)error.value=e.message }
  finally{if(version===generation)loading.value=false}
}
onMounted(()=>{load();timer=setInterval(()=>{if(!document.hidden)load()},4500)})
onUnmounted(()=>{generation++;clearInterval(timer)})
</script>
<template>
  <main class="desk layout">
    <aside class="sidebar">
      <div class="section-title"><h1>{{traveler?'我的工单':'工单队列'}}</h1><button class="icon-button" aria-label="刷新工单" @click="load"><RotateCw :size="16"/></button></div>
      <label class="filter"><ListFilter :size="15"/><span class="sr">工单筛选</span><select v-model="filter"><option value="all">全部工单</option><option value="unread">有未读留言</option><option v-if="!traveler" value="open">待领取</option><option v-if="!traveler" value="mine">我领取的</option><option value="closed">已结单</option></select></label>
      <p v-if="error" class="error" role="alert">{{error}}</p>
      <p v-if="loading" class="muted">正在加载…</p>
      <p v-else-if="!list.length" class="muted empty-small">暂无符合条件的工单</p>
      <button v-for="t in list" :key="t.id" :class="['list-item',{selected:id===t.id}]" @click="id=t.id">
        <span class="list-title">{{t.title||kinds[t.kind]+'工单'}} <strong v-if="!traveler && t.priority==='urgent'">紧急</strong><i v-if="t.unread_count" class="count">{{t.unread_count}}</i></span>
        <span class="subline">{{statusOf(t,traveler)}} <span v-if="!traveler"> · {{serviceGroups[t.service_group]||'综合服务'}}</span> <small>{{dateLabel(t.updated_at || t.created_at)}}</small></span>
      </button>
    </aside>
    <div class="desk-content"><TicketThread v-if="id" :key="id" :id="id" :user="user" @changed="load"/><div v-else class="center-empty"><i><Inbox :size="31"/></i><h2>选择工单</h2><p>{{traveler?'查看处理进度，或给客服留言。':'查看旅客诉求、领取工单并回复。'}}</p></div></div>
  </main>
</template>
