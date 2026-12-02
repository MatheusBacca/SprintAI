<script setup>
import { reactive } from 'vue'
import ConnectionCard from './ConnectionCard.vue'
import { useConnectionsStore } from '@/stores/connections'

const TOKEN_URL = 'https://github.com/settings/tokens'

const store = useConnectionsStore()
const form = reactive({ api_token: '' })

async function submit() {
  const ok = await store.save('github', { api_token: form.api_token || null })
  if (ok) form.api_token = ''
}
</script>

<template>
  <ConnectionCard
    title="GitHub"
    description="Pull requests dos repositórios do GitHub (o WeON Studio), ligados às tarefas pela chave (WAI-XXXX) na branch ou no título."
    :status="store.github"
    :busy="store.busy.github"
    :feedback="store.feedback.github"
    :help-url="TOKEN_URL"
    help-label="Criar token de acesso (GitHub)"
    @submit="submit"
    @test="store.test('github')"
    @remove="store.remove('github')"
  >
    <label class="field">
      <span class="field__label">Token de acesso</span>
      <input
        v-model="form.api_token"
        class="field__input"
        type="password"
        autocomplete="new-password"
        spellcheck="false"
        :required="!store.github.configured"
        :placeholder="store.github.configured ? 'Salvo no Cofre do Windows — deixe em branco para manter' : 'Cole o token aqui'"
      >
      <span class="field__hint">
        Token clássico com o escopo <code>repo</code>, ou fine-grained com acesso aos repositórios e
        permissão de <em>Pull requests</em> (leitura e escrita), <em>Contents</em> e
        <em>Commit statuses</em> (leitura). A escrita é só o merge do Concluir e o rascunho.
      </span>
    </label>
  </ConnectionCard>
</template>
