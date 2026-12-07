<script setup>
import { onMounted, ref } from 'vue'
import { ArrowDown, ArrowUp, BookOpen, ChevronRight, FileQuestion, GitBranch, List, Plus, Save, Search, Trash2, X } from 'lucide-vue-next'
import { api, kinds, rows, types } from './api'
const tab=ref('knowledge'), docs=ref([]), flows=ref([]), gaps=ref([]), preview=ref([]), query=ref('')
const form=ref(null), loading=ref(false), testing=ref(false), saving=ref(false), tested=ref(false), error=ref(''), notice=ref('')
const previewType=ref(''), previewProduct=ref(''), versions=ref([])
const overview=ref(null)
const tabs=[['knowledge','知识库',BookOpen],['flows','服务流程',GitBranch],['gaps','知识缺口',FileQuestion]]
const blankDoc=()=>({kind:'faq',title:'',body:'',source:'',intent:'',product_type:'',product_id:'',valid_from:'',valid_until:'',published:false})
const blankFlow=()=>({kind:'invoice',title:'发票申请',trigger_text:'开发票',fields:[{key:'invoice_title',label:'发票抬头'},{key:'email',label:'接收邮箱'}],published:false})
async function load(){
  loading.value=true
  try {
    const results=await Promise.all([api('/ops/knowledge'),api('/ops/flows'),api('/ops/gaps'),api('/ops/overview').catch(()=>null)])
    ;[docs.value,flows.value,gaps.value]=results.slice(0,3).map(rows)
    overview.value=results[3]
  }catch(e){error.value=e.message}finally{loading.value=false}
}
onMounted(load)
function go(value){tab.value=value;form.value=null;notice.value='';error.value='';tested.value=false}
function edit(item) {
  const defaults=tab.value==='flows'?blankFlow():blankDoc()
  form.value=item?{...defaults,...JSON.parse(JSON.stringify(item))}:defaults
  if(tab.value==='knowledge'){
    for(const field of ['valid_from','valid_until']) form.value[field]=(form.value[field]||'').replace(' ','T').slice(0,16)
    versions.value=[]
    if(item?.id) api('/ops/knowledge/'+item.id+'/versions').then(data=>{versions.value=rows(data)}).catch(e=>{error.value=e.message})
  }
  notice.value='';error.value=''
}
async function save() {
  if(saving.value)return
  saving.value=true;error.value='';notice.value=''
  try {
    const f=form.value
    let body
    if(tab.value==='flows'){
      const names=f.fields.map(x=>x.key.trim())
      if(new Set(names).size!==names.length)throw new Error('每个字段都需要不同的标识。')
      body={id:f.id,kind:f.kind,title:f.title.trim(),trigger_text:f.trigger_text.trim(),fields:f.fields.map((x,i)=>({key:names[i],label:x.label.trim()})),published:!!f.published}
    }else{
      body={id:f.id,version:f.version,kind:f.kind,title:f.title.trim(),body:f.body.trim(),source:f.source.trim(),intent:f.intent.trim(),product_type:f.product_type || null,product_id:f.product_id?Number(f.product_id):null,valid_from:f.valid_from||null,valid_until:f.valid_until||null,published:!!f.published}
    }
    await api('/ops/'+tab.value,body)
    form.value=null;notice.value=body.published?'已保存并发布。':'草稿已保存。'
    await load()
  }catch(e){error.value=e.message}finally{saving.value=false}
}
function move(index,delta) {
  const list=form.value.fields
  ;[list[index],list[index+delta]]=[list[index+delta],list[index]]
}
async function test(value=query.value) {
  if(testing.value||!value.trim())return
  query.value=value;testing.value=true;tested.value=false;error.value='';preview.value=[]
  try{preview.value=rows(await api('/ops/preview',{query:value.trim(),product_type:previewType.value||null,product_id:previewType.value&&previewProduct.value?Number(previewProduct.value):null}));tested.value=true}
  catch(e){error.value=e.message}finally{testing.value=false}
}
function fillGap(gap){go('knowledge');edit();form.value.title=gap.query;query.value=gap.query}
async function restoreVersion(v){
  if(saving.value)return
  saving.value=true;error.value=''
  try{await api('/ops/knowledge/'+form.value.id+'/restore',{version:v.version,current_version:form.value.version});form.value=null;notice.value='已从历史内容创建新版本。';await load()}
  catch(e){error.value=e.message}finally{saving.value=false}
}
</script>
<template>
  <main class="ops outer">
    <div class="page-title"><div><h1>运营工作台</h1><p>维护回答依据与旅客办理流程。</p></div><button v-if="tab!=='gaps'&&!form" class="primary" @click="edit()"><Plus :size="17"/>新建{{tab==='flows'?'流程':'条目'}}</button></div>
    <p v-if="overview" class="notice">近 7 天：新会话 {{overview.sessions_7d}}，新工单 {{overview.tickets_7d}}；当前待领取 {{overview.awaiting_claim}}，处理中 {{overview.in_progress}}；知识缺口 {{overview.knowledge_gap_types}} 类。</p>
    <nav class="tabs" aria-label="运营功能"><button v-for="[id,name,icon] in tabs" :key="id" :class="{active:id===tab}" :disabled="saving" @click="go(id)"><component :is="icon" :size="16"/>{{name}}</button></nav>
    <p v-if="error" class="error" role="alert">{{error}}</p><p v-if="notice" class="notice" role="status">{{notice}}</p>
    <div class="ops-grid">
      <section class="sheet">
        <template v-if="form">
          <div class="section-title"><h2>{{form.id?'编辑':'新建'}}{{tab==='flows'?'服务流程':'知识条目'}}</h2><button class="icon-button" aria-label="关闭编辑" :disabled="saving" @click="form=null"><X :size="18"/></button></div>
          <form class="editor" @submit.prevent="save">
            <div class="form-grid"><label>{{tab==='flows'?'工单类型':'内容类型'}}<select v-model="form.kind"><template v-if="tab==='flows'"><option v-for="k in ['invoice','service','complaint']" :key="k" :value="k">{{kinds[k]}}</option></template><template v-else><option value="faq">FAQ</option><option value="guide">指南</option></template></select></label><label>标题<input v-model="form.title" required maxlength="180"></label></div>
            <template v-if="tab==='flows'"><label>触发问法<input v-model="form.trigger_text" required placeholder="例如：开发票"></label>
              <div class="section-title"><h3>收集字段</h3><button type="button" class="text-btn" :disabled="form.fields.length>=16" @click="form.fields.push({key:'',label:''})"><Plus :size="14"/>添加字段</button></div>
              <p class="muted mini">系统先关联订单，按下列顺序收集信息，经旅客确认后创建工单。</p>
              <div v-for="(f,i) in form.fields" :key="i" class="flow-field"><label>字段标识<input v-model="f.key" pattern="[a-z][a-z0-9_]{0,40}" title="以小写英文开头，最多 41 个小写字母、数字或下划线" required placeholder="invoice_title"></label><label>显示名称<input v-model="f.label" required placeholder="发票抬头"></label><div><button type="button" class="icon-button" aria-label="上移字段" :disabled="i===0" @click="move(i,-1)"><ArrowUp :size="14"/></button><button type="button" class="icon-button" aria-label="下移字段" :disabled="i===form.fields.length-1" @click="move(i,1)"><ArrowDown :size="14"/></button><button type="button" class="icon-button" aria-label="移除字段" :disabled="form.fields.length<=1" @click="form.fields.splice(i,1)"><Trash2 :size="14"/></button></div></div>
            </template>
            <template v-else><label>正文<textarea v-model="form.body" rows="5" required placeholder="填写可向旅客引用的答案或规则…"></textarea></label>
              <div class="form-grid"><label>来源或章节<input v-model="form.source" placeholder="例如：平台指南 · 第三章" required></label><label>知识意图<input v-model="form.intent" placeholder="例如：退改政策" maxlength="100"></label><label>适用产品类型<select v-model="form.product_type" @change="!form.product_type&&(form.product_id='')"><option value="">通用</option><option v-for="(v,k) in types" :key="k" :value="k">{{v}}</option></select></label><label>适用产品 ID（选填）<input v-model="form.product_id" type="number" min="1" :disabled="!form.product_type" placeholder="具体产品编号"></label></div>
              <div class="form-grid"><label>生效时间（北京时间，选填）<input type="datetime-local" v-model="form.valid_from"></label><label>失效时间（北京时间，选填）<input type="datetime-local" v-model="form.valid_until"></label></div>
              <details v-if="form.id" class="details"><summary>历史版本（{{versions.length}}）</summary><article v-for="v in versions" :key="v.version" class="preview-result"><strong>版本 {{v.version}}</strong><small> · 操作账号 #{{v.changed_by}} · {{v.created_at}}</small><pre class="preserve">{{typeof v.snapshot==='string'?v.snapshot:JSON.stringify(v.snapshot,null,2)}}</pre><button type="button" class="secondary small" :disabled="saving" @click="restoreVersion(v)">恢复为新版本</button></article></details>
            </template>
            <div class="editor-footer"><label class="switch-label"><input v-model="form.published" type="checkbox">发布后对旅客生效</label><button class="primary small" :disabled="saving"><Save :size="15"/>{{saving?'正在保存…':'保存'}}</button></div>
          </form>
        </template>
        <template v-else>
          <div class="section-title"><h2>{{tab==='knowledge'?'知识条目':tab==='flows'?'流程配置':'未覆盖的问题'}}</h2><span class="muted mini">{{(tab==='knowledge'?docs:tab==='flows'?flows:gaps).length}} 条</span></div>
          <p v-if="loading" class="muted">正在加载…</p><p v-else-if="!(tab==='knowledge'?docs:tab==='flows'?flows:gaps).length" class="muted empty-small">暂无记录</p>
          <div v-if="tab==='gaps'" v-for="g in gaps" :key="g.id" class="record gap"><div><strong>{{g.query}}</strong><small>出现 {{g.hits}} 次</small></div><div class="button-row"><button class="text-btn" @click="test(g.query)">复测</button><button class="secondary small" @click="fillGap(g)">补充知识</button></div></div>
          <button v-else v-for="r in (tab==='flows'?flows:docs)" :key="r.id" class="record" @click="edit(r)"><div><strong>{{r.title}}</strong><small>{{tab==='flows'?r.trigger_text:(r.kind==='faq'?'FAQ':'指南')+' · '+(r.source||r.intent||'通用知识')}}</small></div><span :class="['pill',{neutral:!r.published}]">{{r.published?'已发布':'草稿'}}</span><ChevronRight :size="16"/></button>
        </template>
      </section>
      <aside class="sheet lookup"><h2><Search :size="17"/>知识检索预览</h2><form @submit.prevent="test()"><label>旅客问法<textarea v-model="query" rows="3" required placeholder="输入旅客的原问题…"></textarea></label><details class="details"><summary>限定产品范围（选填）</summary><label>产品类型<select v-model="previewType"><option value="">通用</option><option v-for="(v,k) in types" :key="k" :value="k">{{v}}</option></select></label><label>产品 ID<input type="number" min="1" v-model="previewProduct" :disabled="!previewType"></label></details><button class="secondary small" :disabled="testing||!query.trim()">{{testing?'正在检索…':'检索已发布内容'}}</button></form><p v-if="tested&&!preview.length" class="muted">未找到匹配的已发布条目。</p><article v-for="r in preview" :key="r.id||r.title" class="preview-result"><h3>{{r.title}}</h3><p class="preserve">{{r.body||r.answer}}</p><small>{{r.source}}</small></article></aside>
    </div>
  </main>
</template>
