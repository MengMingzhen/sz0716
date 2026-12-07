<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ArrowRight, BookOpenText, ChevronRight, ClipboardList, Compass, Eye, EyeOff, Headphones, KeyRound, LoaderCircle, LogOut, MessagesSquare, UserRound } from 'lucide-vue-next'
import { api } from './api'
import TravelerChat from './TravelerChat.vue'
import TicketDesk from './TicketDesk.vue'
import Operations from './Operations.vue'

const me = ref(null), checking = ref(true), busy = ref(false), error = ref('')
const username = ref(''), password = ref(''), reveal = ref(false), page = ref('chat')
const roleNames = {traveler:'旅客', staff:'客服', ops:'运营'}
const portal = {'8010':'staff', '8020':'traveler', '8030':'ops'}[window.location.port] || 'traveler'
const demoAccounts = {traveler:{traveler:'旅客'}, staff:{staff:'客服'}, ops:{operator:'运营'}}[portal]
const links = computed(() => ({
  traveler:[['chat','智能客服',MessagesSquare],['tickets','我的工单',ClipboardList]],
  staff:[['tickets','客服工作台',Headphones]], ops:[['ops','运营工作台',BookOpenText]],
}[me.value?.role] || []))
function enter(user) {
  me.value = user
  page.value = {traveler:'chat',staff:'tickets',ops:'ops'}[user?.role]
  password.value = ''
  error.value = ''
}
function expire() {
  if (!me.value) return
  enter(null)
  error.value = '登录已过期，请重新登录。'
}
async function syncRole() {
  try {
    const user = await api('/me')
    if (user.id !== me.value?.id) {
      enter(user)
      error.value = `当前登录身份已切换为${roleNames[user.role]}。`
    }
  } catch (e) { if (e.status !== 401) error.value = e.message }
}
onMounted(async () => {
  window.addEventListener('session-expired', expire)
  window.addEventListener('session-role-changed', syncRole)
  try { enter(await api('/me')) }
  catch (e) { if (e.status !== 401) error.value = e.message }
  finally { checking.value = false }
})
onUnmounted(() => {
  window.removeEventListener('session-expired', expire)
  window.removeEventListener('session-role-changed', syncRole)
})
async function login() {
  busy.value = true; error.value = ''
  try { enter(await api('/login', {username:username.value.trim(),password:password.value})) }
  catch (e) { error.value = e.status === 401 ? '账号或密码有误，请重新输入。' : e.message }
  finally { busy.value = false }
}
async function logout() {
  busy.value = true
  try { await api('/logout', {}); enter(null); username.value = '' }
  catch (e) { error.value = e.message }
  finally { busy.value = false }
}
</script>

<template>
  <div v-if="checking" class="load-screen"><LoaderCircle class="spin"/> 正在连接服务台…</div>
  <div v-else-if="!me" class="signin">
    <header class="signin-head"><span class="brand"><i><Compass :size="25"/></i>旅途服务台</span><span class="top-note">{{roleNames[portal]}}入口</span></header>
    <main class="signin-shell">
      <section class="login-poster" aria-label="群山环绕的湖泊风景">
        <div><span class="poster-line"></span><h1>旅途服务台</h1><p>行程咨询、订单查询与售后服务</p></div>
      </section>
      <section class="login-panel">
        <div class="login-title"><h2>登录{{roleNames[portal]}}服务台</h2><p>使用{{roleNames[portal]}}账号进入工作台。</p></div>
        <form @submit.prevent="login">
          <label>账号<span class="input-icon"><UserRound :size="17"/><input v-model="username" autocomplete="username" placeholder="输入账号" required maxlength="64"></span></label>
          <label>密码<span class="input-icon"><KeyRound :size="17"/><input v-model="password" :type="reveal?'text':'password'" autocomplete="current-password" placeholder="输入密码" required maxlength="256"><button type="button" class="icon-button" :aria-label="reveal?'隐藏密码':'显示密码'" @click="reveal=!reveal"><component :is="reveal?EyeOff:Eye" :size="17"/></button></span></label>
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <button class="primary login-submit" :disabled="busy"><span>{{busy?'登录中…':'登录'}}</span><ArrowRight :size="18"/></button>
        </form>
        <div class="account-shortcuts"><span>选择演示账号</span><div><button v-for="(name,account) in demoAccounts" :key="account" @click="username=account">{{name}}<ChevronRight :size="13"/></button></div></div>
      </section>
    </main>
  </div>
  <div v-else class="workspace">
    <header class="topbar"><span class="brand"><i><Compass :size="23"/></i>旅途服务台</span>
      <nav aria-label="角色导航"><button v-for="[id,label,icon] in links" :key="id" :class="{active:page===id}" @click="page=id"><component :is="icon" :size="17"/>{{label}}</button></nav>
      <div class="account"><span><b>{{roleNames[me.role]}}</b> {{me.username}}</span><button class="icon-button" :disabled="busy" title="退出登录" aria-label="退出登录" @click="logout"><LogOut :size="17"/></button></div>
    </header>
    <p v-if="error" class="error" role="alert">{{error}}</p>
    <TravelerChat v-if="page==='chat'" :user="me"/>
    <TicketDesk v-else-if="page==='tickets'" :user="me"/>
    <Operations v-else-if="page==='ops'"/>
  </div>
</template>
