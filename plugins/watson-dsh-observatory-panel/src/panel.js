window.__ModuleLoader__.load({
  id:'@local/watson-dsh-observatory',
  factory(require) {
    const {createElement:h, Fragment, useState, useRef, useEffect, useLayoutEffect, useSyncExternalStore} = require('react');
    const ID = '@local/watson-dsh-observatory', KIND = 'watson-observatory', NS = 'watsonObservatory';
    const buttonStyle = {font:'inherit',color:'inherit',background:'var(--dsw-alias-bg-layer-1)',border:'1px solid var(--dsw-alias-border-l1)',borderRadius:6,padding:'0.3rem 0.6rem',cursor:'pointer'};
    function Icon({size=24}) {
      return h('svg',{width:size,height:size,viewBox:'0 0 36 36','aria-hidden':true},h('path',{d:'M8 11h20v14H8zM11 18h3l2.5-3.5 3 7 2-3.5H25',fill:'none',stroke:'currentColor',strokeWidth:2,strokeLinejoin:'round',strokeLinecap:'round'}));
    }
    function More({entries,onOpen,onPinnedChange,onDismiss,t}) {
      const entry = entries.find(e=>e.id===KIND+':overview');
      if (!entry) return null;
      const style = {...buttonStyle,display:'block',width:'100%',textAlign:'start',border:0};
      return h(Fragment,null,
        h('button',{type:'button',role:'menuitem',style,onClick:()=>{onDismiss();onOpen(entry.id);}},t('open')),
        h('button',{type:'button',role:'menuitemcheckbox','aria-checked':entry.pinned,style,onClick:()=>{onPinnedChange(entry.id,!entry.pinned);onDismiss();}},(entry.pinned?'✓ ':'○ ')+t('pin')));
    }
    function Dashboard({t,view:v,mode,now}) {
      const val=(n,suffix='')=>n==null?t('unknown'):Number(n.toFixed(1))+suffix;
      const age = ms=>val(ageSeconds(ms,now),' '+t('seconds'));
      function meter(reading,unit,label) {return reading ? h('span',null,h('meter',{'aria-label':t(label),min:0,max:reading.total,value:reading.used,style:{maxWidth:'5rem',verticalAlign:'middle'}}),' '+val(reading.used)+' / '+val(reading.total)+' '+unit) : t('unknown');}
      const captureAge=ageSeconds(v.captured,now);
      const warning=mode==='sample'?null:captureAge===null?'noTime':captureAge>15?'old':null;
      function list(entries) {return h('dl',{style:{margin:'0.5rem 0'}},entries.map(([key,value])=>h('div',{key,style:{display:'flex',justifyContent:'space-between',gap:12,padding:'0.2rem 0',borderBottom:'1px solid var(--dsw-alias-border-l1)'}},h('dt',null,t(key)),h('dd',{style:{margin:0,textAlign:'end'}},value))));}
      function section(title,contents,opened=false) {return h('details',{open:opened,style:{paddingBlock:'0.5rem'}},h('summary',{style:{fontWeight:600,cursor:'pointer'}},t(title)),contents);}
      function requests(rows,active) {return rows===null?t('unknown'):!rows.length?t('empty'):h('ol',{style:{paddingInlineStart:'1.4rem'}},rows.map((r,i)=>h('li',{key:i,style:{marginBlock:'0.4rem'}},
        h('strong',null,t(r.kind)), ' · ', active?t(r.stage):t(r.previous)+' → '+t(r.outcome), ' · ', val(active?r.elapsed:r.duration,' ms'),
        !active&&r.first!=null?' · '+t('first')+': '+val(r.first,' ms'):null)));}
      return h(Fragment,null,
        warning?h('p',{role:'status',style:{padding:'0.4rem',border:'1px solid var(--dsw-alias-border-l1)',fontWeight:650}},t(warning)):null,
        mode==='sample'?null:list([['captured',age(v.captured)],['observedAt',v.observed===null?t('unknown'):new Date(v.observed).toISOString()],['flowAge',age(v.observed)]]),
        section('path',list([['route',t(v.route)],['gateway',t(v.gateway)],['headroom',t(v.headroom)],['litellm',t(v.litellm)],['backend',t(v.backend)]]),true),
        section('inProgress',requests(v.active,true),true),section('recent',requests(v.recent,false),true),
        section('counters',list(COUNTERS.map(k=>[k,val(v.counters[k])]))),
        section('resources',list([['ram',meter(v.ram,'GiB','ram')],['vram',meter(v.vram,'MiB','vram')],['cpu',val(v.cpu,'%')],['gpu',val(v.gpu,'%')],['context',val(v.context)],['resourceAge',age(v.resourceTime)]])),
        h('p',null,t('limits')));
    }
    const subscribeVisible = cb=>{document.addEventListener('visibilitychange',cb);return ()=>document.removeEventListener('visibilitychange',cb);};
    const visible = ()=>!document.hidden;
    function Body({useTabInfo,t}) {
      const {tab}=useTabInfo();
      const foreground=useSyncExternalStore(subscribeVisible,visible);
      // A detached, collapsed or background tab keeps no file capability or telemetry.
      return tab.visible && foreground ? h(Panel,{t,signal:tab.signal}) : null;
    }
    function Panel({t,signal}) {
      const [state,set]=useState({mode:'sample',view:EXAMPLE});
      const [now,setNow]=useState(Date.now);
      const input=useRef(null), importButton=useRef(null), operation=useRef(null), generation=useRef(0);
      useLayoutEffect(()=>{
        const stop=()=>{generation.current++;operation.current?.abort();};
        signal.addEventListener('abort',stop);
        return ()=>{stop();signal.removeEventListener('abort',stop);};
      },[signal]);
      useEffect(()=>{
        if (!state.view || state.mode==='sample') return;
        setNow(Date.now()); const id=setInterval(()=>setNow(Date.now()),1000); return ()=>clearInterval(id);
      },[state.mode]);
      function begin() {
        generation.current++; operation.current?.abort(); const op=new AbortController(); operation.current=op;
        if (signal.aborted) op.abort();
        return op;
      }
      const update=(op,next)=>{if (!op.signal.aborted && !signal.aborted && !document.hidden) set(next);};
      async function loadFile(e) {
        const file=e.target.files?.[0]; e.target.value=''; if (!file) return;
        const op=begin(); update(op,{mode:'waiting'});
        try { const view=await readSnapshot(file);update(op,{mode:'imported',view}); }
        catch { update(op,{mode:'unavailable'}); }
      }
      async function chooseWatch() {
        const ticket=++generation.current;
        let op;
        try {
          const [handle]=await window.showOpenFilePicker({multiple:false,excludeAcceptAllOption:true,types:[{description:t('title'),accept:{'application/json':['.json']}}]});
          if (generation.current!==ticket || signal.aborted || document.hidden) return;
          op=begin(); update(op,{mode:'waiting'});
          follow(handle,op.signal,view=>update(op,{mode:'watching',view}),()=>{update(op,{mode:'unavailable'});op.abort();});
        } catch(e) {
          if (e?.name==='AbortError' || (!op && generation.current!==ticket)) return;
          update(op||begin(),{mode:'unavailable'});
        }
      }
      const btn=(key,click,ref)=>h('button',{type:'button',style:buttonStyle,onClick:click,ref},t(key));
      return h('section',{'aria-label':t('title'),style:{height:'100%',boxSizing:'border-box',overflow:'auto',overflowWrap:'anywhere',padding:'0.8rem 1rem',color:'var(--dsw-alias-label-primary)',fontSize:'0.9rem',lineHeight:1.45}},
        h('h2',{style:{fontSize:'1.15rem',margin:'0 0 0.3rem'}},t('title')),h('p',null,t('intro')),
        h('div',{style:{display:'flex',flexWrap:'wrap',gap:6}},btn('importFile',()=>input.current?.click(),importButton),
          h('input',{hidden:true,ref:input,type:'file',accept:'.json,application/json',onChange:loadFile}),
          typeof window.showOpenFilePicker==='function'?btn('watch',chooseWatch):null,
          state.mode==='sample'?null:btn('reset',()=>{begin();set({mode:'sample',view:EXAMPLE});importButton.current?.focus();})),
        h('p',{style:{color:'var(--dsw-alias-label-secondary)'}},t('help')),
        (state.mode==='sample'||state.mode==='unavailable') ? h('div',null,h('p',null,t('instructions')),h('code',null,'.\\Watson.ps1 -Watch'),h('br'),h('code',null,'.\\Watson.ps1 -Export'),h('br'),h('code',null,'.runtime\\observatory\\watson-observatory.json')) : null,
        h('p',{role:'status'},h('strong',null,t(state.mode)),state.mode==='unavailable'?' · '+t('invalid'):null),
        state.view?h(Dashboard,{t,mode:state.mode,view:state.view,now}):null);
    }
    return {inject:['slots','locale','sidebarRightTabs'], apply(ctx) {
      ctx.effect(()=>ctx.locale.register(NS,messages));
      const t=ctx.locale.bind(NS);
      ctx.effect(()=>ctx.sidebarRightTabs.register({id:ID,kind:KIND,title:()=>t('title'),guide:[{id:'overview',order:75,title:()=>t('title'),description:()=>t('description'),icon:Icon}]}));
      const register=(slot,options,component)=>ctx.effect(()=>ctx.slots.inject(slot,()=>ctx.slots.register({name:slot,locale:NS,...options},component)));
      register('sidebar.right.pane.tab',{key:ID},Body);
      register('sidebar.right.tab.guide.actions',{id:KIND+'-actions',order:30},More);
    }};
  }
});
