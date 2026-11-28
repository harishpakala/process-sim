<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ShieldCheck, Send, RefreshCw } from 'lucide-vue-next'

type AasElement = { modelType: string; idShort: string; valueType?: string; value?: unknown; [key: string]: unknown }
type AasDocument = { id: string; idShort: string; submodelElements?: AasElement[] }
type GovernanceState = { version: number; documents: AasDocument[]; templates: Record<string,AasDocument> }
type ChangeResult = { message_id: string; decision: 'ACCEPTED'|'REJECTED'|'DEFERRED'; committed: boolean; repository_version: number; triggered_policies: string[]; evaluated_contracts: {contract_id:string;verdict:string}[] }

const props = defineProps<{
  domain: 'assetinventory'|'productcatalog'
  identityValues: string[]
  title: string
}>()
const emit = defineEmits<{ (e:'committed'):void }>()
const state = ref<GovernanceState|null>(null)
const collectionPath = ref('')
const elements = ref<{path:string;element:AasElement;operation:'CREATE'|'UPDATE'}[]>([])
const selectedPath = ref('')
const editedValue = ref('')
const loading = ref(false)
const submitting = ref(false)
const error = ref('')
const result = ref<ChangeResult|null>(null)

const rootCollection = computed(()=>props.domain==='assetinventory'?'Assets':'Products')
const domainName = computed(()=>props.domain==='assetinventory'?'Asset Inventory':'Product Catalog')

function propertyMap(items:AasElement[], prefix:string, out:{path:string;element:AasElement}[]=[]){
  for(const item of items||[]){
    const path=prefix?prefix+'.'+item.idShort:item.idShort
    if(item.modelType==='Property')out.push({path,element:item})
    if(item.modelType==='SubmodelElementCollection'&&Array.isArray(item.value))propertyMap(item.value as AasElement[],path,out)
  }
  return out
}
function valuesOf(items:AasElement[]):string[]{
  const values:string[]=[]
  for(const item of items||[]){
    if(item.modelType==='Property' && typeof item.value==='string')values.push(item.value)
    if(item.modelType==='SubmodelElementCollection'&&Array.isArray(item.value))values.push(...valuesOf(item.value as AasElement[]))
  }
  return values
}
function findRecord(document:AasDocument){
  const root=(document.submodelElements||[]).find(e=>e.idShort===rootCollection.value)
  if(!root||!Array.isArray(root.value))return null
  const targets=props.identityValues.filter(Boolean)
  const candidates=(root.value as AasElement[]).filter(e=>e.modelType==='SubmodelElementCollection')
  const scored=candidates.map(e=>({element:e,score:valuesOf([e]).filter(v=>targets.includes(v)).length}))
    .sort((a,b)=>b.score-a.score)
  if (!scored[0]?.score || (scored[1] && scored[1].score === scored[0].score)) return null
  return scored[0].element
}
async function refresh(clearResult = true){
  loading.value=true;error.value='';if(clearResult)result.value=null
  try{
    const response=await fetch('/api/governance/state')
    const payload=await response.json()
    if(!response.ok)throw new Error(payload.error||'SELiRA repository state unavailable')
    state.value=payload
    const expectedId=props.domain==='assetinventory'?'https://example.org/sm/tep-asset-inventory':'https://example.org/sm/tep-product-catalog-instance'
    const document=(payload.documents as AasDocument[]).find(d=>d.id===expectedId || d.idShort===(props.domain==='assetinventory'?'AssetInventory':'TEP_ProductCatalog'))
    if(!document)throw new Error('The selected engineering Submodel is not registered with SELiRA')
    const record=findRecord(document)
    if(!record)throw new Error('Could not resolve this Explorer record to a unique native AAS element. No change was submitted.')
    const template=payload.templates?.[document.id]
    if(!template)throw new Error('The registered Submodel template is unavailable; editing is disabled.')
    const templatePrefix=rootCollection.value+'.'+(props.domain==='assetinventory'?'Asset':'Product')+'.'
    const allowed = new Map<string, AasElement>(
      propertyMap(template.submodelElements || [], '')
        .filter(item => item.path.startsWith(templatePrefix) && item.element.modelType === 'Property')
        .map(item => [item.path.slice(templatePrefix.length), item.element] as [string, AasElement])
    )
    collectionPath.value = rootCollection.value + '.' + record.idShort
    const existing = propertyMap((record.value || []) as AasElement[], collectionPath.value)
    const existingByRelative = new Map<string, {path: string; element: AasElement}>(
      existing.map(item => [
        item.path.slice(collectionPath.value.length + 1), item
      ] as [string, {path: string; element: AasElement}])
    )
    // Offer template-defined properties whether present (UPDATE) or absent (CREATE).
    const available: {path: string; element: AasElement; operation: 'CREATE' | 'UPDATE'}[] = []
    for (const [relative, definition] of allowed.entries()) {
      const current = existingByRelative.get(relative)
      if (current) {
        if (current.element.modelType !== 'Property' || current.element.valueType !== definition.valueType) continue
        available.push({path: current.path, element: current.element, operation: 'UPDATE'})
      } else {
        available.push({
          path: collectionPath.value + '.' + relative,
          element: {...definition, value: ''},
          operation: 'CREATE'
        })
      }
    }
    elements.value = available.sort((a, b) => a.path.localeCompare(b.path))
    if(!elements.value.length)throw new Error('No Property elements conforming to the registered AAS template were found for this record')
    selectedPath.value=elements.value[0].path
    editedValue.value=String(elements.value[0].element.value??'')
  }catch(e){error.value=e instanceof Error?e.message:String(e)}
  finally{loading.value=false}
}
watch(selectedPath,path=>{
  const found=elements.value.find(x=>x.path===path)
  editedValue.value=String(found?.element.value??'')
})
watch(()=>[props.domain,props.title,...props.identityValues],()=>{void refresh()})
onMounted(()=>{void refresh()})
const selectedElement=computed(()=>elements.value.find(x=>x.path===selectedPath.value)?.element||null)

function contractTitle(id:string):string {
  if(id==='SC_01') return 'Asset-to-product reference integrity'
  return id
}
function contractExplanation(id:string, verdict:string):string {
  if(id==='SC_01' && verdict==='F') {
    return 'The candidate asset must reference exactly one product in the Product Catalog. Its ProductIdentifier must match the ProductIdentifier of that product. The proposed candidate did not satisfy this requirement. Select or enter the canonical ProductIdentifier of an existing product, then submit the change again.'
  }
  if(verdict==='F') return 'This integrity contract reported a violation. The change was not committed.'
  if(verdict==='U') return 'The contract could not be evaluated conclusively with the available information.'
  if(verdict==='NA') return 'This contract was not applicable to the candidate change.'
  return 'The candidate satisfies this integrity contract.'
}
async function submit(){
  if(!state.value||!selectedElement.value||submitting.value)return
  submitting.value=true;error.value='';result.value=null
  try{
    const original=selectedElement.value
    const selected=elements.value.find(x=>x.path===selectedPath.value)
    if(!selected)throw new Error('Selected template property is no longer available')
    const payload={...original,value:editedValue.value}
    const response=await fetch('/api/governance/change',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        header:{message_id:crypto.randomUUID(),source:'TEP-NEXUS-Explorer',message_type:'InformationChangeProposed'},
        domain:{name:props.domain,submodel_id:(state.value.documents.find(d=>d.idShort===(props.domain==='assetinventory'?'AssetInventory':'TEP_ProductCatalog'))||{} as AasDocument).id},
        operation:{type:selected.operation,id_short_path:selectedPath.value,expected_version:state.value.version},
        payload
      })
    })
    const data=await response.json()
    if(!response.ok)throw new Error(data.error||'SELiRA rejected the change request')
    result.value=data
    if(data.committed){await refresh(false);emit('committed')}
  }catch(e){error.value=e instanceof Error?e.message:String(e)}
  finally{submitting.value=false}
}
</script>

<template>
  <section class="aas-editor">
    <div class="aas-editor-heading">
      <div><h3><ShieldCheck :size="17"/> Propose an AAS change</h3><p>{{domainName}} · {{title}}</p></div>
      <button class="secondary" type="button" :disabled="loading||submitting" @click="() => refresh()"><RefreshCw :size="14"/> Refresh</button>
    </div>
    <p class="aas-editor-note">Changes are prepared as native AAS Submodel Elements and submitted to SELiRA. The repository is not modified directly by this editor.</p>
    <p v-if="loading" role="status">Resolving native AAS element…</p>
    <p v-if="error" class="catalog-disclaimer" role="alert">{{error}}</p>
    <template v-if="!loading&&elements.length">
      <label class="aas-editor-field">Engineering property
        <select v-model="selectedPath" :disabled="submitting">
          <option v-for="item in elements" :key="item.path" :value="item.path">{{item.path.replace(collectionPath+'.','')}} · {{item.operation}}</option>
        </select>
      </label>
      <label class="aas-editor-field">Proposed value
        <input v-model="editedValue" :disabled="submitting" :type="selectedElement?.valueType==='xs:integer'||selectedElement?.valueType==='xs:double'||selectedElement?.valueType==='xs:float'?'number':'text'"/>
      </label>
      <div class="aas-editor-meta"><span>Submodel version: {{state?.version}}</span><span>{{elements.find(x=>x.path===selectedPath)?.operation}} · {{selectedElement?.modelType}} · {{selectedElement?.valueType||'unspecified'}}</span></div>
      <button class="primary" type="button" :disabled="submitting||loading||editedValue===String(selectedElement?.value??'')" @click="submit"><Send :size="14"/> {{submitting?'Submitting to SELiRA…':'Submit change for qualification'}}</button>
    </template>
    <div v-if="result" class="aas-editor-result" :class="result.decision.toLowerCase()" role="status" aria-live="polite">
      <strong class="result-heading">{{result.decision}}</strong>
      <span>{{result.committed?'The proposed AAS change passed governance and was committed to the repository.':'The proposed AAS change was not committed. The existing repository data remains unchanged.'}}</span>
      <div v-for="contract in result.evaluated_contracts" :key="contract.contract_id" class="contract-explanation">
        <div class="contract-title">
          <strong>{{contractTitle(contract.contract_id)}}</strong>
          <span class="contract-verdict" :class="contract.verdict.toLowerCase()">{{contract.verdict==='F'?'Failed':contract.verdict==='V'?'Passed':contract.verdict==='U'?'Uncertain':'Not applicable'}}</span>
        </div>
        <p>{{contractExplanation(contract.contract_id,contract.verdict)}}</p>
        <small>Contract reference: {{contract.contract_id}}</small>
      </div>
      <small>Request {{result.message_id}} · repository version {{result.repository_version}}</small>
    </div>
  </section>
</template>

<style scoped>
.aas-editor{
  margin-top:18px;padding:18px;border:1px solid #34758a;border-radius:12px;
  background:linear-gradient(145deg,#102b3b 0%,#102238 58%,#13263d 100%)!important;
  color:#e5f3fb!important;display:grid;gap:14px;
  box-shadow:inset 0 1px 0 rgba(103,232,249,.08),0 12px 30px rgba(2,8,23,.18)
}
.aas-editor-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}
.aas-editor-heading h3{display:flex;align-items:center;gap:8px;margin:0;font-size:1rem;color:#f0f8ff}
.aas-editor-heading h3 svg{color:#67e8f9}
.aas-editor-heading p,.aas-editor-note{margin:4px 0 0;color:#b7ccdc;font-size:.84rem}
.aas-editor-field{display:grid;gap:7px;font-size:.86rem;font-weight:600;color:#dcecf7}
.aas-editor-field input,.aas-editor-field select{
  width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid #42647b;
  border-radius:7px;background:#0c192a!important;color:#eaf4ff!important;
  color-scheme:dark;font:inherit
}
.aas-editor-field input:focus,.aas-editor-field select:focus{
  outline:2px solid #47c7c3;outline-offset:1px;border-color:#47c7c3
}
.aas-editor-field input:disabled,.aas-editor-field select:disabled{opacity:.65;cursor:not-allowed}
.aas-editor-meta{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;color:#b7ccdc;font-size:.78rem}
.aas-editor-result{display:grid;gap:9px;padding:14px;border:1px solid #31576d;border-radius:8px;background:#0c192a;color:#e5f3fb}
.aas-editor-result.accepted{border-left:3px solid #22c55e}
.aas-editor-result.rejected{border-left:3px solid #ef4444}
.aas-editor-result.deferred{border-left:3px solid #f59e0b}
.aas-editor-result small{overflow-wrap:anywhere;color:#b7ccdc}
.result-heading{font-size:1rem}
.contract-explanation{display:grid;gap:6px;padding:10px;border:1px solid #31576d;border-radius:7px;background:#102b3b}
.contract-title{display:flex;justify-content:space-between;align-items:center;gap:10px}
.contract-explanation p{margin:0;color:#d5e6f2;line-height:1.5;font-size:.88rem}
.contract-verdict{font-size:.76rem;font-weight:700;text-transform:uppercase}
.contract-verdict.f{color:#fca5a5}.contract-verdict.v{color:#86efac}.contract-verdict.u{color:#fcd34d}.contract-verdict.na{color:#cbd5e1}
.aas-editor :deep(.secondary){background:#15384a;color:#e5f3fb;border-color:#34758a}
.aas-editor :deep(.primary){background:#47c7c3;color:#05202c;border-color:#47c7c3}
@media(max-width:640px){.aas-editor{padding:14px}.aas-editor-heading{align-items:flex-start;flex-direction:column}}
</style>
