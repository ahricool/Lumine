<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowLeft, ArrowRight, Eye, EyeOff, Mail } from 'lucide-vue-next'
import { ApiError, auth } from './account'
import logo from './logo.svg'

const props = defineProps<{ onLogin: () => Promise<void> }>()
const step = ref<'email' | 'setup' | 'password'>('email')
const email = ref('')
const password = ref('')
const confirm = ref('')
const busy = ref(false)
const visible = ref(false)
const message = ref('')
const error = ref('')
const first = ref<HTMLInputElement>()
const heading = computed(
  () => ({ email: '用户登录', setup: '设置登录密码', password: '输入密码' })[step.value],
)

function changeStep(next: typeof step.value) {
  step.value = next
  password.value = confirm.value = message.value = error.value = ''
  visible.value = false
  nextTick(() => first.value?.focus())
}

async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = message.value = ''
  try {
    if (step.value === 'email') {
      const result = await auth('lookup', { email: email.value })
      changeStep(result.needsPasswordSetup ? 'setup' : 'password')
    } else {
      const result = await auth('login', {
        email: email.value,
        password: password.value,
        passwordConfirm: step.value === 'setup' ? confirm.value : undefined,
      })
      if (result.requiresRelogin) {
        changeStep('password')
        message.value = '密码已设置，请重新输入密码登录。'
      } else {
        await props.onLogin()
      }
    }
  } catch (e) {
    if (step.value === 'setup' && e instanceof ApiError && e.status === 409) changeStep('password')
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <main class="sign-in">
    <div class="scene" aria-hidden="true" inert>
      <iframe src="https://ahri.cool/" title="梦桜庭院" tabindex="-1" referrerpolicy="no-referrer"></iframe>
    </div>
    <form class="card" @submit.prevent="submit">
      <div class="brand"><img :src="logo" alt="" />Lumine</div>
      <div class="steps"><i /><i :class="{ filled: step !== 'email' }" /></div>
      <h1>{{ heading }}</h1>
      <p class="hint">{{ step === 'email' ? '输入邮箱，继续访问你的工作台。' : email }}</p>
      <label v-if="step === 'email'"
        >邮箱
        <span class="control">
          <input
            ref="first"
            v-model.trim="email"
            type="email"
            autocomplete="username"
            placeholder="请输入邮箱"
            maxlength="255"
            required
            :readonly="busy"
          />
          <Mail :size="18" />
        </span>
      </label>
      <template v-else>
        <input type="hidden" name="email" autocomplete="username" :value="email" />
        <label
          >{{ step === 'setup' ? '新密码' : '登录密码' }}
          <span class="control">
            <input
              ref="first"
              v-model="password"
              :type="visible ? 'text' : 'password'"
              :autocomplete="step === 'setup' ? 'new-password' : 'current-password'"
              :placeholder="step === 'setup' ? '至少 6 个字符' : '请输入密码'"
              required
              :readonly="busy"
            />
            <button type="button" :aria-label="visible ? '隐藏密码' : '显示密码'" @click="visible = !visible">
              <component :is="visible ? EyeOff : Eye" :size="18" />
            </button>
          </span>
        </label>
        <label v-if="step === 'setup'"
          >确认密码
          <input
            v-model="confirm"
            :type="visible ? 'text' : 'password'"
            autocomplete="new-password"
            placeholder="请再次输入密码"
            required
            :readonly="busy"
          />
        </label>
      </template>
      <p v-if="error" class="failure" role="alert">{{ error }}</p>
      <p v-if="message" class="success" role="status">{{ message }}</p>
      <button class="btn primary" :disabled="busy">
        {{ busy ? '请稍候…' : step === 'email' ? '下一步' : step === 'setup' ? '设置密码' : '登录' }}
        <ArrowRight v-if="!busy" :size="16" />
      </button>
      <button
        v-if="step !== 'email'"
        type="button"
        class="back"
        :disabled="busy"
        @click="changeStep('email')"
      >
        <ArrowLeft :size="14" />使用其他邮箱
      </button>
    </form>
  </main>
</template>

<style scoped>
.sign-in {
  position: relative;
  isolation: isolate;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  min-height: 100dvh;
  padding: 40px clamp(32px, 8vw, 180px);
  background: linear-gradient(145deg, #dceced, #fff1f6 55%, #eae4ff);
}
.scene {
  position: fixed;
  inset: 0;
  overflow: hidden;
  z-index: -1;
  pointer-events: none;
}
iframe {
  position: absolute;
  border: 0;
  height: 100%;
  width: calc(135% + 108px);
  left: -35%;
}
.card {
  width: min(100%, 402px);
  padding: 36px 38px 40px;
  border-radius: 24px;
  border: 1px solid #ffffffcf;
  background: #ffffffea;
  backdrop-filter: blur(22px);
  box-shadow: 0 20px 72px #33234429;
}
.brand {
  gap: 9px;
  font-size: 21px;
}
.brand img {
  width: 34px;
}
.steps {
  display: flex;
  gap: 5px;
  margin: 32px 0 15px;
}
.steps i {
  width: 28px;
  height: 4px;
  border-radius: 4px;
  background: #e1dff0;
}
.steps i:first-child,
.steps i.filled {
  background: var(--purple);
}
h1 {
  font-size: 27px;
}
.hint {
  margin: 9px 0 25px;
  color: #64687d;
  overflow-wrap: anywhere;
  font-size: 14px;
}
.control {
  position: relative;
  display: block;
}
.control > svg,
.control button {
  position: absolute;
  right: 14px;
  top: 50%;
  transform: translateY(-50%);
  color: #84899e;
}
input {
  height: 46px;
  font-size: 15px;
  color: #22243a;
  background: #ffffffd9;
  padding-right: 44px;
}
input:focus {
  outline: 3px solid #7050ef1c;
  border-color: var(--purple);
}
.primary {
  margin-top: 23px;
  height: 46px;
  font-size: 15px;
}
.back {
  margin-top: 20px;
  font-size: 13px;
  color: #55596d;
}
.success,
.failure {
  margin-top: 14px;
  color: #187456;
}
.failure {
  color: #b52a47;
}
@media (max-width: 760px) {
  .sign-in {
    align-items: flex-end;
    justify-content: center;
    padding: 60px 18px max(6dvh, 20px);
  }
  iframe {
    width: calc(100% + 200px);
    left: -100px;
    height: 80%;
    top: -13%;
    mask-image: linear-gradient(black 79%, transparent);
  }
  .card {
    padding: 24px;
    border-radius: 20px;
  }
  .steps {
    margin-top: 21px;
  }
  input {
    font-size: 16px;
  }
}
</style>
