// Isolated Desktop adapter fixture: no host profile, plugin install, agent, or ambient credentials.
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const { pathToFileURL } = require('node:url');

async function run() {
  const {port, token, model, cap, context, question} = JSON.parse(fs.readFileSync(0, 'utf8'));
  if (!process.versions.electron || !Number.isInteger(port) || port < 1 || port > 65535) throw Error();
  const baseURL = `http://127.0.0.1:${port}/v1`;
  const request = globalThis.fetch;
  let requests = 0;
  globalThis.fetch = (input, init) => {
    if (String(input.url ?? input) !== baseURL + '/chat/completions' ||
        (init?.method ?? input.method) !== 'POST' || requests !== 0) throw Error('invalid probe transport');
    requests++;
    return request(input, {...init, redirect:'error'});
  };
  const shipped = createRequire(path.join(path.dirname(process.execPath),'resources','app.asar','dsh','package.json'));
  const name = '@deepseek-ai/dsh-llm-pi-ai';
  const { version } = shipped(name+'/package.json');
  const plugin = await import(pathToFileURL(shipped.resolve(name)).href);
  const { Context } = await import(pathToFileURL(shipped.resolve('@deepseek-ai/cordis')).href);
  const provider = 'watson-civilian-probe';
  const providers = {[provider]: {apiKeyEnv:'CIVILIAN_ONE_USE', api:'openai-completions',baseURL,
    models:[{id:model,name:'Qwen4 Compact probe',input:['text'],contextWindow:context,maxTokens:cap}],
    retryPolicy:{mode:'normal',maxRetries:0}, timeoutMs:25000}};
  let adapter;
  // RC4 creates a Cordis Service in apply(). Use the shipped container and
  // inject only two memory-only fixture services, never the Desktop host/loader.
  const ctx = new Context();
  ctx.provide('credentials', {resolve:async ref => ref === 'CIVILIAN_ONE_USE' ? {value:token} : undefined});
  ctx.provide('llm', {
    registerConfigurableProviders(){}, registerModelDiscovery(){},
    registerAdapter(routes,value) {
      if (adapter || routes.length!==1 || routes[0]!==provider) throw Error();
      adapter = value;
    },
  });
  await ctx.plugin({inject:['llm','credentials'], apply(child) {
    plugin.apply(child,{providers:{get:()=>providers}});
  }});
  const catalog=await adapter.listModels(provider);
  if(catalog.length!==1 || catalog[0].id!==model) throw Error();
  const call=await adapter.prepareCall(provider,model);
  const opts={provider,model,maxTokens:cap,temperature:0,messages:[{role:'user',content:[{type:'text',text:question}]}]};
  let answer='',usage,finish;
  for await(const chunk of call.stream(opts)) {
    if(chunk.type==='text-delta') answer+=chunk.text;
    if(chunk.type==='usage') usage=[chunk.usage.inputTokens,chunk.usage.outputTokens,chunk.usage.totalTokens];
    if(chunk.type==='finish') finish=chunk.reason.kind;
  }
  if (requests !== 1) throw Error('probe request missing');
  process.stdout.write(JSON.stringify({version,provider:call.model.provider,model:call.model.id,answer,usage,finish}));
}
run().catch(() => {process.exitCode=1;});
