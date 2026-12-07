<script setup>
// 管理员"用户与角色"页（API 2.13，台账修复任务 7）。
// 约束以后端错误为准：前端不重复判断，失败用 ElMessage 显示后端 message。
import { ref, computed, onMounted } from 'vue'
import { UsersRound, ShieldCheck, KeyRound, Plus, RefreshCw } from 'lucide-vue-next'
import { ElMessage } from 'element-plus'
import api from '../api/index.js'

const activeTab = ref('users')

// ---------- 通用 ----------
function notifyError(res) {
  ElMessage.error(`【${res?.code ?? 500}】${res?.message || '请求失败'}${res?.trace_id ? ` · trace_id: ${res.trace_id}` : ''}`)
}

// ---------- 用户页签 ----------
const userLoading = ref(false)
const userRows = ref([])
const userTotal = ref(0)
const userPage = ref(1)
const userPageSize = ref(20)
const userFilter = ref({ user_type: '', employee_role: '', status: '' })

const USER_TYPE_OPTIONS = [
  { value: 'CUSTOMER', label: '客户' },
  { value: 'EMPLOYEE', label: '员工' },
]
const EMPLOYEE_ROLE_OPTIONS = ['理财顾问', '客户经理', '风控专员', '管理员', '内部员工']
const STATUS_OPTIONS = ['正常', '禁用', '冻结', '注销']

async function loadUsers() {
  userLoading.value = true
  const res = await api.adminUsers({
    page: userPage.value,
    page_size: userPageSize.value,
    user_type: userFilter.value.user_type || undefined,
    employee_role: userFilter.value.employee_role || undefined,
    status: userFilter.value.status || undefined,
  })
  userLoading.value = false
  if (res.code !== 200) { notifyError(res); return }
  userRows.value = res.data?.items || []
  userTotal.value = res.data?.total || 0
}

function searchUsers() {
  userPage.value = 1
  loadUsers()
}

// 修改角色弹窗：从角色列表里勾选（停用角色不出现在可选项）
const roleDialogUser = ref(null)
const roleDialogChecked = ref([])
const roleDialogSaving = ref(false)

function openUserRolesDialog(user) {
  roleDialogUser.value = user
  roleDialogChecked.value = (user.roles || []).map((r) => r.id)
}
async function saveUserRoles() {
  if (!roleDialogChecked.value.length) { ElMessage.warning('至少保留一个角色'); return }
  roleDialogSaving.value = true
  const res = await api.adminUserRoles(roleDialogUser.value.id, roleDialogChecked.value)
  roleDialogSaving.value = false
  if (res.code !== 200) { notifyError(res); return }
  ElMessage.success('角色已更新')
  roleDialogUser.value = null
  loadUsers()
}

// ---------- 角色页签 ----------
const roleLoading = ref(false)
const roleRows = ref([])
async function loadRoles() {
  roleLoading.value = true
  const res = await api.adminRoles()
  roleLoading.value = false
  if (res.code !== 200) { notifyError(res); return }
  roleRows.value = res.data || []
}
// 修改用户角色的可选项：只列启用中的角色（停用的不能再绑定）
const bindableRoles = computed(() => roleRows.value.filter((r) => r.status === '启用'))

// 新建角色弹窗
const createVisible = ref(false)
const createForm = ref({ code: '', name: '', remark: '' })
const createSaving = ref(false)
function openCreateDialog() {
  createForm.value = { code: '', name: '', remark: '' }
  createVisible.value = true
}
async function saveCreate() {
  const f = createForm.value
  if (!/^[a-z][a-z0-9_]{1,31}$/.test(f.code)) { ElMessage.warning('角色代码须小写字母开头，2-32 位小写字母、数字、下划线'); return }
  if (!f.name.trim()) { ElMessage.warning('请填写角色名称'); return }
  createSaving.value = true
  const res = await api.adminRoleCreate({ code: f.code, name: f.name.trim(), remark: f.remark?.trim() || undefined })
  createSaving.value = false
  if (res.code !== 200) { notifyError(res); return }
  ElMessage.success('角色已创建')
  createVisible.value = false
  loadRoles()
}

// 编辑角色弹窗（名称/备注/状态；内置角色不能改名、不能停用——控件禁用，后端约束兜底）
const editVisible = ref(false)
const editForm = ref({ id: null, code: '', name: '', remark: '', status: '启用', is_builtin: false })
const editSaving = ref(false)
function openEditDialog(role) {
  editForm.value = {
    id: role.id, code: role.code, name: role.name,
    remark: role.remark || '', status: role.status, is_builtin: Boolean(role.is_builtin),
  }
  editVisible.value = true
}
async function saveEdit() {
  const f = editForm.value
  if (!f.name.trim()) { ElMessage.warning('请填写角色名称'); return }
  editSaving.value = true
  const payload = { remark: f.remark?.trim() || null, status: f.status }
  if (!f.is_builtin) payload.name = f.name.trim()
  const res = await api.adminRoleUpdate(f.id, payload)
  editSaving.value = false
  if (res.code !== 200) { notifyError(res); return }
  ElMessage.success('角色已保存')
  editVisible.value = false
  loadRoles()
}

// 配置权限弹窗：权限按模块分组，el-tree 勾选；角色现有权限是权限码，按 GET /permissions 的 id 映射
const permVisible = ref(false)
const permRole = ref(null)
const permGroups = ref([])
const permTree = ref([])
const permTreeRef = ref(null)
const permSaving = ref(false)
const permLoading = ref(false)

async function openPermDialog(role) {
  permRole.value = role
  permVisible.value = true
  permLoading.value = true
  const res = await api.adminPermissions()
  permLoading.value = false
  if (res.code !== 200) { notifyError(res); permVisible.value = false; return }
  permGroups.value = res.data || []
  permTree.value = permGroups.value.map((g) => ({
    key: `module:${g.module}`,
    label: g.module,
    children: g.permissions.map((p) => ({ key: `perm:${p.id}`, label: `${p.name}（${p.code}）`, permId: p.id, permCode: p.code })),
  }))
  // 等 DOM 就绪再回显勾选：按权限码找到权限 id（角色接口返回的是权限码数组）
  const codeToId = new Map()
  for (const g of permGroups.value) for (const p of g.permissions) codeToId.set(p.code, p.id)
  const checkedKeys = (role.permissions || [])
    .map((code) => codeToId.get(code))
    .filter(Boolean)
    .map((id) => `perm:${id}`)
  setTimeout(() => { permTreeRef.value?.setCheckedKeys(checkedKeys) }, 0)
}

async function savePerms() {
  const tree = permTreeRef.value
  if (!tree) return
  // 只取叶子（权限项）的勾选；getCheckedKeys(true) 排除父节点半选
  const keys = [...tree.getCheckedKeys(true)]
  const ids = keys
    .filter((k) => String(k).startsWith('perm:'))
    .map((k) => Number(String(k).slice(5)))
    .filter((n) => Number.isInteger(n) && n > 0)
  permSaving.value = true
  const res = await api.adminRolePermissions(permRole.value.id, ids)
  permSaving.value = false
  if (res.code !== 200) { notifyError(res); return }
  ElMessage.success('权限已更新')
  permVisible.value = false
  loadRoles()
}

function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString('zh-CN', { hour12: false })
}

onMounted(() => { loadUsers(); loadRoles() })
</script>

<template>
  <div>
    <el-page-header class="page-header" @back="() => {}">
      <template #content><span class="page-title-text">用户与角色</span></template>
      <template #extra>
        <el-tag size="small" type="info" effect="plain"><ShieldCheck :size="12" style="vertical-align:-2px;margin-right:3px" />仅管理员</el-tag>
      </template>
    </el-page-header>
    <div class="mb-16"><el-text type="info" size="small">姓名、号码按后端掩码展示 · 内置角色不能改名、停用 · 约束以后端返回为准</el-text></div>

    <el-tabs v-model="activeTab" class="system-tabs">
      <!-- ============ 用户页签 ============ -->
      <el-tab-pane name="users">
        <template #label><span class="row" style="gap:5px"><UsersRound :size="14" /> 用户</span></template>

        <div class="row wrap mb-16" style="gap:8px">
          <el-select v-model="userFilter.user_type" placeholder="类型" clearable style="width:120px" size="small" @change="searchUsers">
            <el-option v-for="o in USER_TYPE_OPTIONS" :key="o.value" :value="o.value" :label="o.label" />
          </el-select>
          <el-select v-model="userFilter.employee_role" placeholder="岗位" clearable style="width:130px" size="small" @change="searchUsers">
            <el-option v-for="r in EMPLOYEE_ROLE_OPTIONS" :key="r" :value="r" :label="r" />
          </el-select>
          <el-select v-model="userFilter.status" placeholder="状态" clearable style="width:110px" size="small" @change="searchUsers">
            <el-option v-for="s in STATUS_OPTIONS" :key="s" :value="s" :label="s" />
          </el-select>
          <el-button size="small" :icon="RefreshCw" @click="searchUsers">刷新</el-button>
        </div>

        <el-table v-loading="userLoading" :data="userRows" size="small" style="width:100%">
          <el-table-column prop="username" label="账号" min-width="110" />
          <el-table-column prop="real_name" label="姓名" width="90" />
          <el-table-column label="类型" width="76" align="center">
            <template #default="{ row }">
              <el-tag size="small" :type="row.user_type === 'CUSTOMER' ? 'success' : 'primary'" effect="plain">{{ row.user_type === 'CUSTOMER' ? '客户' : '员工' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="岗位 / 等级" width="110">
            <template #default="{ row }">{{ row.employee_role || row.customer_level || '—' }}</template>
          </el-table-column>
          <el-table-column prop="phone" label="手机号" min-width="120">
            <template #default="{ row }"><span class="mono tiny">{{ row.phone || '—' }}</span></template>
          </el-table-column>
          <el-table-column label="状态" width="72" align="center">
            <template #default="{ row }">
              <el-tag size="small" :type="row.status === '正常' ? 'success' : 'info'">{{ row.status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="角色" min-width="150">
            <template #default="{ row }">
              <el-tag v-for="r in row.roles" :key="r.id" size="small" effect="plain" style="margin-right:4px" :type="r.status === '停用' ? 'info' : 'primary'">{{ r.name }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="最近登录" width="150" align="right">
            <template #default="{ row }"><span class="tiny">{{ fmtTime(row.last_login_time) }}</span></template>
          </el-table-column>
          <el-table-column label="操作" width="100" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openUserRolesDialog(row)">修改角色</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="row" style="justify-content:flex-end;margin-top:12px">
          <el-pagination
            v-model:current-page="userPage"
            v-model:page-size="userPageSize"
            :total="userTotal"
            :page-sizes="[10, 20, 50]"
            layout="total, sizes, prev, pager, next"
            small
            @current-change="loadUsers"
            @size-change="searchUsers"
          />
        </div>
      </el-tab-pane>

      <!-- ============ 角色页签 ============ -->
      <el-tab-pane name="roles">
        <template #label><span class="row" style="gap:5px"><KeyRound :size="14" /> 角色</span></template>

        <div class="row between wrap mb-16">
          <span class="tiny muted">角色不提供删除，不用的角色改为停用；停用的角色不能再绑定给用户。</span>
          <el-button size="small" type="primary" :icon="Plus" @click="openCreateDialog">新建角色</el-button>
        </div>

        <el-table v-loading="roleLoading" :data="roleRows" size="small" style="width:100%">
          <el-table-column prop="code" label="代码" width="140">
            <template #default="{ row }"><span class="mono tiny">{{ row.code }}</span></template>
          </el-table-column>
          <el-table-column prop="name" label="名称" min-width="110" />
          <el-table-column label="类型" width="86" align="center">
            <template #default="{ row }">
              <el-tag size="small" :type="row.is_builtin ? 'warning' : 'info'" effect="plain">{{ row.is_builtin ? '内置' : '自定义' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="72" align="center">
            <template #default="{ row }">
              <el-tag size="small" :type="row.status === '启用' ? 'success' : 'info'">{{ row.status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="remark" label="备注" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">{{ row.remark || '—' }}</template>
          </el-table-column>
          <el-table-column label="权限数" width="76" align="right">
            <template #default="{ row }">{{ (row.permissions || []).length }}</template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openEditDialog(row)">编辑</el-button>
              <el-button size="small" text type="primary" @click="openPermDialog(row)">配置权限</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <!-- 修改用户角色弹窗 -->
    <el-dialog :model-value="Boolean(roleDialogUser)" title="修改角色" width="420px" @close="roleDialogUser = null">
      <template v-if="roleDialogUser">
        <div class="small" style="margin-bottom:10px">
          用户 <b>{{ roleDialogUser.real_name }}</b>（{{ roleDialogUser.username }}）
        </div>
        <el-checkbox-group v-model="roleDialogChecked">
          <el-checkbox v-for="r in bindableRoles" :key="r.id" :value="r.id" style="display:flex">
            {{ r.name }}<span class="tiny muted mono" style="margin-left:6px">{{ r.code }}</span>
          </el-checkbox>
        </el-checkbox-group>
        <div class="tiny muted mt-12">员工的内置角色必须与岗位一致、每个用户恰好一个内置角色——约束以后端返回的错误为准。</div>
      </template>
      <template #footer>
        <el-button size="small" @click="roleDialogUser = null">取消</el-button>
        <el-button size="small" type="primary" :loading="roleDialogSaving" @click="saveUserRoles">保存</el-button>
      </template>
    </el-dialog>

    <!-- 新建角色弹窗 -->
    <el-dialog v-model="createVisible" title="新建角色" width="440px">
      <el-form label-width="80px" size="small">
        <el-form-item label="角色代码" required>
          <el-input v-model="createForm.code" placeholder="小写字母开头，2-32 位小写字母、数字、下划线" />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="createForm.name" maxlength="50" placeholder="角色显示名称" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="createForm.remark" type="textarea" :rows="2" maxlength="255" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="createVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="createSaving" @click="saveCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 编辑角色弹窗 -->
    <el-dialog v-model="editVisible" title="编辑角色" width="440px">
      <el-form label-width="80px" size="small">
        <el-form-item label="角色代码">
          <el-input :model-value="editForm.code" disabled />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="editForm.name" maxlength="50" :disabled="editForm.is_builtin" />
          <div v-if="editForm.is_builtin" class="tiny muted" style="margin-top:2px">内置角色不能改名</div>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="editForm.remark" type="textarea" :rows="2" maxlength="255" />
        </el-form-item>
        <el-form-item label="状态">
          <el-radio-group v-model="editForm.status">
            <el-radio value="启用">启用</el-radio>
            <el-radio value="停用" :disabled="editForm.is_builtin">停用</el-radio>
          </el-radio-group>
          <div v-if="editForm.is_builtin" class="tiny muted" style="margin-top:2px">内置角色不能停用</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="editVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="editSaving" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>

    <!-- 配置权限弹窗 -->
    <el-dialog v-model="permVisible" :title="`配置权限 · ${permRole?.name || ''}`" width="480px">
      <div v-loading="permLoading" style="min-height:200px">
        <el-tree
          v-if="permTree.length"
          ref="permTreeRef"
          :data="permTree"
          node-key="key"
          show-checkbox
          default-expand-all
          :props="{ label: 'label', children: 'children' }"
        />
        <div class="tiny muted" style="margin-top:8px">勾选是整体替换：保存后角色的权限就是当前勾选的集合。约束（如管理员必须保留 system.role.manage）以后端返回为准。</div>
      </div>
      <template #footer>
        <el-button size="small" @click="permVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="permSaving" @click="savePerms">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.system-tabs :deep(.el-tabs__item) { font-size: 13.5px; }
.mono { font-family: ui-monospace, Consolas, monospace; }
</style>
