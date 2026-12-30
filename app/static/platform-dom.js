async function officialPage(p) {
  'use strict';
  const shadow = document.querySelector('wujie-app')?.shadowRoot;
  const root = p.platform === 'channels' ? (shadow || document) : document;
  const all = (s,scope=root)=>Array.from(scope.querySelectorAll(s));
  const visible=e=>!!e && e.getClientRects().length>0 && getComputedStyle(e).visibility!=='hidden';
  const clean=s=>String(s||'').replace(/[\u200b\ufeff]/g,'').replace(/\u00a0/g,' ').trim();
  const text=e=>clean(e?.innerText ?? e?.textContent);
  const one=(xs,name)=>{if(xs.length!==1)throw Error(name+'：官方控件'+(xs.length?'不唯一':'未找到'));return xs[0];};
  const vis=s=>all(s).filter(visible);
  // Channels photo posts use a structured description. Do not copy the
  // original object (it also contains signed URLs and unrelated metadata).
  function channelsVideo(post){
    const d=post.desc, m=d?.media?.[0], title=d?.shortTitle;
    if(post.objectType!==0||d?.mediaType!==4||m?.mediaType!==4||typeof post.objectId!=='string'||
       !Array.isArray(d.media)||d.media.length!==1||!Array.isArray(title)||title.length!==1||
       typeof title[0]?.shortTitle!=='string'||typeof d.description!=='string'||
       ![m.width,m.height,m.videoPlayLen,post.createTime].every(n=>Number.isSafeInteger(n)&&n>0)||
       ('effectiveTime' in post&&!Number.isSafeInteger(post.effectiveTime)))return;
    return {short_title:title[0].shortTitle,caption:d.description,width:m.width,height:m.height,
      length:m.videoPlayLen,visible_type:post.visibleType,effective_time:post.effectiveTime??null};
  }
  function channelsAlbum(post){
    const d=post.desc,rich=d?.finderNewlifeDesc;
    if(post.objectType!==7||d?.mediaType!==2||typeof post.objectId!=='string'||
       !Array.isArray(d.media)||d.media.length<3||d.media.length>18||
       typeof d.description!=='string'||typeof rich?.richTextTitle!=='string'||
       typeof rich.richTextJson!=='string'||('effectiveTime' in post&&!Number.isSafeInteger(post.effectiveTime)))return;
    let lines;
    try{lines=JSON.parse(rich.richTextJson);}catch{return;}
    if(!Array.isArray(lines)||lines[0]?.insert!==rich.richTextTitle||
       lines[1]?.insert!=='\n'||lines[1]?.attributes?.header!==1)return;
    let full='';
    const topics=[],positions=[];
    for(const part of lines){
      if(typeof part?.insert!=='string')return;
      const topic=part.attributes?.topic_ref;
      if(topic!==undefined){
        if(topic!==part.insert||!/^#[^#\s]+$/.test(topic))return;
        topics.push(topic);positions.push(full.length);
      }
      full+=part.insert;
    }
    if(full!==d.description)return;
    const rawCaption=full.trimEnd();
    const prefix=rawCaption.slice(0,positions[0]??rawCaption.length);
    if((topics.length&&!prefix.endsWith(' '))||/(?:^|\s)#[^\s]+/.test(prefix))return;
    // Only normalize the platform's separators between native topic nodes.
    // Keep the title, paragraph breaks and all spacing before the first topic.
    for(let i=0;i<topics.length;i++){
      const end=positions[i]+topics[i].length;
      if(i===topics.length-1){
        if(end!==rawCaption.length)return;
      }else{
        const gap=rawCaption.slice(end,positions[i+1]);
        if(gap!==' '&&gap!=='  ')return;
      }
    }
    const caption=prefix+topics.join(' ');
    const media=[];
    for(const m of d.media){
      if(m?.mediaType!==2||typeof m.md5sum!=='string'||!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(m.md5sum)||
         !/^[1-9]\d*$/.test(m.fileSize)||![m.width,m.height,Number(m.fileSize)].every(n=>Number.isSafeInteger(n)&&n>0))return;
      media.push({uuid:m.md5sum,width:m.width,height:m.height,size:Number(m.fileSize)});
    }
    return {title:rich.richTextTitle,caption,topics,media,visible_type:post.visibleType,
            effective_time:'effectiveTime' in post?post.effectiveTime:null};
  }
  function scheduledRow(row,checkboxOnly=false){
    const selector='input[type=radio],input[type=checkbox]';
    const labels=['立即发布','定时发布'].map(name=>one(radio(name),name));
    const inputs=labels.map(label=>one(all(selector,label),'抖音发布时间选项'));
    if(all(selector,row).length!==2||inputs[0].type!==inputs[1].type)return false;
    return inputs.every((input,i)=>{
      const label=labels[i],expected=i===1;
      if(label.parentElement!==row||input.disabled||input.indeterminate||input.checked!==expected)return false;
      const marked=label.getAttribute('data-checked');
      if(input.type==='radio')return !checkboxOnly&&(marked===null||marked===String(expected));
      // React 初始 checked 属性可能仍指向立即发布。只读实时属性和同一标签的状态。
      return input.type==='checkbox'&&input.parentElement===label&&input.className.startsWith('radio-native-')&&
        input.value===String(i)&&marked===String(expected);
    });
  }
  function douyinCalendarOpen(){
    // Semi 的常驻时间输入框也可能带 semi-datepicker。仅排除明确的
    // 单输入框外壳；展开标识、独立浮层、滚轮或未知结构都阻止提交。
    if(vis('.semi-datepicker-day,.semi-datepicker-navigation,.semi-datepicker-switch-time,.semi-datepicker-footer,.semi-scrolllist-item-wheel,.semi-datepicker-panel').length)return true;
    const roots=vis('.semi-datepicker');
    if(!roots.length)return false;
    const field=fieldElement('schedule_time');
    if(!field||roots.length!==1)return true;
    const box=roots[0];
    return !box.contains(field)||box.querySelectorAll('input').length!==1||
      box.matches('[aria-expanded="true"],[role="dialog"]')||
      !!box.querySelector('[aria-expanded="true"],[role="dialog"],[role="grid"],table')||
      document.activeElement===field||!!text(box);
  }
  const chLabels={location:'位置',collection:'添加到合集',activity:'活动',music:'音乐',declaration:'视频标注',link:'链接'};
  function fieldElement(field) {
    if (field==='title') return vis('input[placeholder*="作品标题"],input[placeholder*="填写标题"]').at(0);
    if (field==='short_title') return vis('input[placeholder*="短标题"]').at(0);
    if (field==='schedule_time') {
      const inputs=vis('input[placeholder="日期和时间"],input[placeholder="请选择发表时间"]');
      return inputs.length===1 ? inputs[0] : null;
    }
    if (p.platform==='channels') {
      const row=vis('.form-item').find(e=>text(e.querySelector('.label'))===chLabels[field]);
      const selectors={location:'.position-display',collection:'.post-album-display',activity:'.activity-display',declaration:'.mark-tag-select',music:'.link-display-wrap',link:'.link-display-wrap'};
      return row?.querySelector(selectors[field]||'.form-item-body') || row?.querySelector('.form-item-body');
    }
    const selectors={declaration:'[class^="selectBox-"]',collection:'.semi-select',location:'.semi-select-filterable',hotspot:'.semi-select-filterable',music:'[class*="music"]'};
    if (field==='collection') return vis('.semi-select').find(e=>!e.className.includes('select-mix-type')&&!e.className.includes('filterable')&&text(e)!=='位置');
    if (field==='location') return vis('.semi-select-filterable').at(0);
    if (field==='hotspot') return vis('.semi-select-filterable').find(e=>text(e).includes('热点')) || vis('.semi-select-filterable').at(-1);
    if (field==='music') return vis('[class^=action-]').find(e=>/选择音乐|更换音乐|修改音乐/.test(text(e)));
    return vis(selectors[field]||'[data-never-match]').at(0);
  }
  function readField(field) {
    if(p.platform==='douyin'&&field==='activity'){
      const tokens=vis('[data-mention=activity]').map(e=>text(e).toLowerCase());
      if(!tokens.length)return '不参与活动';
      const cards=vis('[class*=activity-right]');
      const matched=cards.filter(e=>tokens.includes(text(e.querySelector('[class^=title-]')).toLowerCase()));
      const selected=matched.length===tokens.length?matched:cards.filter(e=>text(e.querySelector('[class^=added-]'))==='已添加');
      return selected.map(e=>text(e.querySelector('[class^=title-]'))).join('、')||tokens.join('、');
    }
    const e=fieldElement(field);
    if (p.platform==='douyin'&&field==='music') {const name=vis('[class^=sub-desc-title-]').at(0);return name?text(name):'不添加音乐';}
    if (!e) return null;
    if ('value' in e) return e.value;
    if(field==='collection'&&/^(请选择合集|选择合集|不选择合集)$/.test(text(e)))return '不选择合集';
    if(p.platform==='douyin'&&field==='location'&&(!text(e)||/^输入/.test(text(e))))return '不显示位置';
    if(p.platform==='douyin'&&field==='hotspot'&&(!text(e)||/^点击输入/.test(text(e))))return '不关联热点';
    if (p.platform==='channels') {
      const sel={location:'.location-name',collection:'.display-text',declaration:'.select-display',activity:'.activity-display-wrap',music:'.music-name,.display-text'}[field];
      if (sel && e.querySelector(sel)) return text(e.querySelector(sel));
      if (field==='location') return text(e);
      if (field==='declaration') return text(e.querySelector('.select-display'));
      if (field==='music' && text(e)==='选择背景音乐') return '不添加音乐';
    }
    return text(e);
  }
  function channelsSchedule(){
    // The readonly outer input may show the requested minute even while the
    // native selected item (which the publisher submits) is still "00".
    if(p.platform!=='channels'||location.origin!=='https://channels.weixin.qq.com'||
       !['/platform/post/create','/platform/post/finderNewLifeCreate'].includes(location.pathname))return null;
    const outer=fieldElement('schedule_time');
    const picker=outer?.closest('.weui-desktop-picker__date-time');
    if(!picker)return null;
    // The native lists remain mounted after blur. Read only the unique
    // selected items inside this field, including when its popup is closed.
    const unique=s=>{
      const items=all(s,picker);
      return items.length===1?items[0]:null;
    };
    const selected=s=>clean(unique(s)?.textContent);
    const inner=unique('.weui-desktop-picker__time input[placeholder="请选择时间"]');
    const labels=all('.weui-desktop-picker__panel__label',picker).map(el=>parseInt(el.textContent,10));
    const day=selected('table.weui-desktop-picker__table a.weui-desktop-picker__selected:not(.weui-desktop-picker__faded)');
    const hour=selected('.weui-desktop-picker__time__hour > li.weui-desktop-picker__selected');
    const minute=selected('.weui-desktop-picker__time__minute > li.weui-desktop-picker__selected');
    if(!inner||labels.length!==2||!labels.every(Number.isInteger)||!/^\d{1,2}$/.test(day)||
       !/^(?:[01]\d|2[0-3])$/.test(hour)||!/^[0-5]\d$/.test(minute))return null;
    const date=[labels[0],String(labels[1]).padStart(2,'0'),day.padStart(2,'0')].join('-');
    return {outer:outer.value,inner:inner.value,date,hour,minute,
            closed:!all('.weui-desktop-picker__dd',picker).some(visible)};
  }
  function radio(value) {return vis('label').filter(e=>text(e)===value&&e.querySelector('input[type=radio],input[type=checkbox]'));}
  function coverState() {
    if(p.platform==='douyin'){
      const srcs=vis('.coverControl-CjlzqC img').map(e=>e.getAttribute('src')||'');
      return {src:srcs[0]||'',horizontal:srcs[1]||'',check:text(root.querySelector('.cover-check')||document.querySelector('.cover-check'))};
    }
    const img=root.querySelector('.cover-preview-wrap .vertical-img-wrap img');
    return {src:img?(img.getAttribute('src')||''):'',horizontal:'',check:''};
  }
  function coverEditor() {
    if(p.platform==='douyin')return vis('.dy-creator-content-modal').at(0)||null;
    return vis('.edit-cover-dialog').at(-1)||null;
  }
  function coverConfirmPoint() {
    const dialog=coverEditor();
    if(!dialog)return null;
    const label=p.platform==='douyin'?'完成':'确认';
    // 视频号改版后弹窗里“确认”会同时出现外层 weui-desktop-btn_wrp 和内层按钮，
    // 旧逻辑要求恰好一个按钮，于是一直判成“没有确认按钮”。这里优先取官方主按钮。
    const buttons=all('button',dialog).filter(visible).filter(e=>text(e)===label);
    if(!buttons.length)return null;
    const button=buttons.find(e=>/weui-desktop-btn_primary|primary/.test(String(e.className)))||buttons.at(-1);
    button.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    const rect=button.getBoundingClientRect();
    const x=rect.left+rect.width/2,y=rect.top+rect.height/2;
    if(rect.width<=0||rect.height<=0)return null;
    return {x,y};
  }
  function coverUploadReady() {
    if(p.platform!=='channels')return true;
    const dialog=coverEditor();
    if(!dialog)return false;
    const image=dialog.querySelector('.cr-image,img[alt=preview],.crop-image-container img');
    if(!image)return false;
    if(image.tagName==='CANVAS')return image.width>0&&image.height>0;
    return !!(image.getAttribute('src')||image.currentSrc);
  }
  function coverToast() {
    if(p.platform!=='channels')return '';
    return [...all('[class*=toast]',root),...all('[class*=toast]',document)].filter(visible).map(text).join(' ');
  }
  function findTarget() {
    if (p.radio) return one(radio(p.radio),p.radio);
    if (p.selector) {
      let es=vis(p.selector); if(p.text!==undefined)es=es.filter(e=>text(e)===p.text); if(p.number!==undefined)es=es.filter(e=>parseInt(text(e),10)===p.number);
      return p.index!==undefined ? es[p.index] : one(es,p.selector);
    }
    if (p.option!==undefined) {
      if(p.platform==='douyin'&&p.field==='music') {const item=one(vis('[class^=song-name]').filter(e=>text(e)===p.option),'音乐');return item.closest('[class^=card-wrapper]').querySelector('button');}
      let es;
      if (p.platform==='channels') {
        const scopes={location:'.location-filter-wrap',collection:'.post-album-wrap .filter-wrap',activity:'.activity-filter-wrap',declaration:'.mark-tag-options',music:'.post-with-link:has(.bgm-form-content-wrap) .link-list-options'};
        const scope=root.querySelector(scopes[p.field]||'body')||root;
        es=all('.option-item,.mark-tag-option,.bgm-item-wrap,.no-add-wrap,[role=option],li',scope).filter(visible).filter(e=>text(e)===p.option||text(e.querySelector('.name,.option-main,.song-info .title,.wordings'))===p.option);
      } else {
        es=vis('.semi-select-option,[role=option],label').filter(e=>text(e)===p.option||text(e).split('\n')[0]===p.option);
        if(!es.length)es=vis('div,span').filter(e=>!e.children.length&&text(e)===p.option);
      }
      return one(es,p.option);
    }
    if (p.button) {
      let scope=root;
      if(p.dialog) {
        const dialogs=vis('[role=dialog],.semi-modal-content,.weui-desktop-dialog');
        if(dialogs.length)scope=dialogs.at(-1);
      }
      return one(all('button',scope).filter(visible).filter(e=>text(e)===p.button),p.button);
    }
    if (p.field==='content') {
      const e=editor(),leaf=Array.from(e.querySelectorAll('[data-string]:not([data-enter])')).find(n=>clean(n.textContent)&&n.getBoundingClientRect().width>0);
      return leaf||e;
    }
    if (p.field) {const e=fieldElement(p.field);if(!e)throw Error('找不到官方设置：'+p.field);return e;}
    throw Error('无效的控件');
  }
  function editor(){return one(vis('[contenteditable]').filter(e=>e.getAttribute('contenteditable')!=='false'),'作品描述');}
  function inputValue(e,value,blur=true) {
    if(!e)throw Error('找不到输入框');
    if(e.readOnly)throw Error('此选项需要通过官方选择器填写');
    const win=e.ownerDocument.defaultView||window;
    Object.getOwnPropertyDescriptor(e.tagName==='TEXTAREA'?win.HTMLTextAreaElement.prototype:win.HTMLInputElement.prototype,'value').set.call(e,value);
    e.dispatchEvent(new win.Event('input',{bubbles:true,composed:true}));
    e.dispatchEvent(new win.Event('change',{bubbles:true,composed:true}));
    if(blur)e.blur();
  }
  switch(p.action) {
    case 'close_music_picker': {
      const panel=vis('.semi-sidesheet-content').find(e=>text(e).startsWith('选择音乐'));
      if(!panel)return false;
      one(all('button.semi-sidesheet-close',panel).filter(visible),'关闭音乐选择').click();
      return true;
    }
    case 'navigate_empty_channels': {
      const allowed=['/platform/post/create','/platform/post/finderNewLifeCreate'];
      if(p.platform!=='channels'||!allowed.includes(p.path))throw Error('无效的官方发布页');
      if(vis('.thumb-item,video').length)throw Error('官方页已有素材，请保留草稿并另开发布页');
      const ed=vis('[contenteditable]').find(e=>e.getAttribute('contenteditable')!=='false');
      if(ed&&clean(ed.innerText))throw Error('官方页已有文案，请保留草稿并另开发布页');
      if(['title','short_title'].some(key=>clean(readField(key))))throw Error('官方页已有标题，请保留草稿并另开发布页');
      const app=document.querySelector('#app')?.__vue__;
      if(!app?.$router)throw Error('未找到官方导航，请重新连接发布页');
      if(app.$route?.path!==p.path)await app.$router.push(p.path);
      return true;
    }
    case 'clear_field': {
      const e=fieldElement(p.field);
      if(p.platform==='douyin'&&p.field==='music') {
        const card=root.querySelector('[class^=sub-desc-title-]')?.closest('[class*=container-del-]');
        one(card?all('[class^=del-]',card):[],'删除音乐').click();return true;
      }
      const clear=e?.querySelector('.semi-select-clear,.delete-icon,.remove-icon,.clear-icon');
      if(!clear)throw Error('官方页面未找到清空'+p.field+'的控件，请在官方页清空后重新核对');
      clear.click();return true;
    }
    case 'set_activity': {
      const cards=vis('[class*=activity-right]');
      const target=p.value==='不参与活动'?null:one(cards.filter(e=>text(e.querySelector('[class^=title-]'))===p.value),'官方活动');
      for(const c of cards){if(c!==target&&text(c.querySelector('[class^=added-]'))==='已添加')c.querySelector('[class^=added-]').click();}
      if(target&&readField('activity')!==p.value)target.querySelector('[class^=title-]').click();return true;
    }
    case 'search_option': {
      if(p.platform==='douyin'&&['location','hotspot'].includes(p.field)) {inputValue(fieldElement(p.field)?.querySelector('input'),p.value,false);return true;}
      const selectors=p.platform==='channels'?{location:'input[placeholder="搜索附近位置"]',activity:'input[placeholder="搜索活动"]',music:'input[placeholder*="搜索歌名"]'}:{music:'input[placeholder*="搜索"]'};
      const es=vis(selectors[p.field]||'[data-never-match]');const box=one(es,'搜索');box.focus();inputValue(box,p.value,false);return true;
    }
    case 'activate': {
      const e=findTarget();
      if(p.field==='music'&&p.platform==='channels'&&e.matches('.bgm-item-wrap')){
        e.dispatchEvent(new MouseEvent('mouseenter'));
        await Promise.resolve();
        one(all('button',e).filter(b=>text(b)==='选择'),'选择此曲').click();
      } else if(p.platform==='channels'&&p.field==='music') {
        (e.querySelector('.wordings')||e).click();
      } else e.click();
      return true;
    }
    case 'exists':
      if(p.platform==='douyin'&&p.selector==='.semi-datepicker')return douyinCalendarOpen();
      return vis(p.selector).length>0;
    case 'cover_state':return coverState();
    case 'cover_editor_ready':return !!coverEditor();
    case 'cover_upload_ready':return coverUploadReady();
    case 'cover_toast':return coverToast();
    case 'cover_confirm_point':return coverConfirmPoint();
    case 'open_cover_editor': {
      if(p.platform==='douyin'){
        const control=vis('.coverControl-CjlzqC .cover-Jg3T4p').at(0);
        if(!control)throw Error('抖音页面没有找到封面入口');
        control.click();
        return true;
      }
      const entry=vis('.cover-preview-wrap .edit-btn').at(0);
      if(!entry)throw Error('视频号页面没有找到封面编辑入口');
      entry.click();
      return true;
    }
    case 'channels_schedule':return channelsSchedule();
    case 'calendar_month': {const es=vis('.weui-desktop-picker__panel__label');return es.slice(0,2).map(e=>parseInt(text(e),10));}
    case 'wheel_selected': {
      const wheel=one(vis('.semi-scrolllist-item-wheel.undefined-list-'+p.name),'时间滚轮');
      const item=all('li',wheel).find(e=>/时$|分$/.test(text(e)));
      return item?parseInt(text(item),10):null;
    }
    case 'wheel_scroll': {
      // The wheel duplicates its option list and keeps three rows of padding,
      // so clicking an off-screen item selects the wrong minute.
      const wheel=one(vis('.semi-scrolllist-item-wheel.undefined-list-'+p.name),'时间滚轮');
      const outer=wheel.querySelector('.semi-scrolllist-list-outer');
      const items=all('li',wheel);
      if(!outer||items.length<2)throw Error('时间滚轮尚未就绪');
      const step=items[1].offsetTop-items[0].offsetTop;
      if(!step)throw Error('无法读取时间滚轮行高');
      const cycle=Number(p.cycle)||60,duplicated=items.length>=cycle*2;
      const max=Math.max(0,outer.scrollHeight-outer.clientHeight);
      let top=outer.scrollTop+Number(p.steps)*step;
      if(top<0)top=duplicated?top+cycle*step:0;
      if(top>max)top=duplicated?top-cycle*step:max;
      outer.scrollTop=Math.max(0,Math.min(max,top));
      outer.dispatchEvent(new Event('scroll',{bubbles:true}));
      return outer.scrollTop;
    }
    case 'finish_channels_declaration_exit': {
      const path={image:'/platform/post/finderNewLifeCreate',video:'/platform/post/create'}[p.media_type];
      if(p.platform!=='channels'||!document.hidden||location.origin!=='https://channels.weixin.qq.com'||
         !path||location.pathname!==path)throw Error('视频号后台发布页不匹配，未操作声明');
      const menus=vis('.mark-tag-options');
      if(!menus.length)return false;
      const panel=one(menus,'视频号声明下拉框');
      if(!p.value||readField('declaration')!==p.value||!fieldElement('declaration')?.contains(panel)||
         text(one(all('.mark-tag-option.is-selected',panel).filter(visible),'视频号已选声明'))!==p.value)
        throw Error('视频号声明读回不一致，未操作下拉框');
      if(!panel.matches('.mark-tag-options.zoom-in-top-leave-active')||getComputedStyle(panel).opacity!=='0')
        throw Error('视频号声明下拉框尚未退出，请先核对');
      // The selected item has a separate animation. Leave it and all other
      // controls untouched. Only this panel's own exit transition may finish.
      const exits=panel.getAnimations();
      if(!exits.length||!exits.every(a=>a.effect?.target===panel&&a.playState==='running'&&
         ['opacity','transform'].includes(a.transitionProperty)))throw Error('视频号声明退出动画无法确认，未操作');
      for(const exit of exits)exit.finish();
      return true;
    }
    case 'douyin_video_calendar': {
      // 只读原视频工作页。透明的上传成功提示仅允许请求一帧，不作为上传或发布成功的凭据。
      const after=p.document!=null;
      const panels=vis('.semi-popover-wrapper-show'),box=panels[0];
      const stalled=document.timeline?.currentTime===0&&box?.matches('.semi-animated.semi-semi-tooltip-bounceIn')&&
        getComputedStyle(box).opacity==='0';
      if(p.platform!=='douyin'||document.visibilityState!=='hidden'||location.origin!=='https://creator.douyin.com'||
         location.pathname!=='/creator-micro/content/post/video'||(after&&p.document!==performance.timeOrigin)||
         vis('iframe[src*=captcha],[class*=captcha],.verify-dialog,[role=alert],[role=dialog],.semi-modal-content,.semi-form-field-error-message').length)
        return false;
      const notices=vis('.semi-toast'),messages=vis('.semi-toast-content');
      if(notices.length||messages.length){
        if((!stalled&&!after)||notices.length!==1||messages.length!==1)return false;
        const notice=notices[0],content=messages[0];
        if(!notice.matches('.semi-toast.semi-toast-success')||!notice.contains(content)||
           getComputedStyle(notice).opacity!=='0'||text(notice)!==text(content)||
           !/^极速上传成功，上传时间[0-9]{1,3}秒$/.test(text(content)))return false;
      }
      if(!after&&!stalled)return null;
      const field=fieldElement('schedule_time');
      const row=field?.closest('div[class^="row-"]');
      if(!row||!field.matches('input.semi-input[placeholder="日期和时间"]')||field.disabled||
         !/^\d{4}-\d\d-\d\d \d\d:\d\d$/.test(p.slot)||field.value!==p.slot||!scheduledRow(row,true))return false;
      if(after&&(notices.length||!(document.timeline?.currentTime>0)))return 'waiting';
      if(after&&!panels.length&&!douyinCalendarOpen())return performance.timeOrigin;
      if(panels.length!==1||box.contains(field))return false;
      const inside=s=>all(s,box).filter(visible);
      const dates=inside('.semi-datepicker-switch-date'),times=inside('.semi-datepicker-switch-time');
      if(inside('.semi-datepicker').length!==1||dates.length!==1||times.length!==1||
          text(dates[0])+' '+text(times[0])!==p.slot)return false;
      if(after&&getComputedStyle(box).opacity!=='1')return 'waiting';
      return performance.timeOrigin;
    }
    case 'blur_douyin_calendar': {
      // Semi listens for an outside press. A synthetic click alone leaves the
      // time input focused. Never move the pointer, issue click, or edit a value.
      const field=fieldElement('schedule_time');
      const panel=one(vis('.semi-popover-wrapper-show'),'抖音日期浮层');
      const inside=s=>one(all(s,panel).filter(visible),'抖音日期浮层时间');
      const heading=()=>one(vis('span[class^="title-content-"]').filter(e=>text(e)==='发布时间'),'抖音发布时间标题');
      const title=heading();
      const row=field?.closest('div[class^="row-"]');
      const titleShape=()=>{
        const children=title.parentElement.children;
        if(children.length===1)return true;
        if(p.media_type!=='video'||children.length!==2||children[0]!==title)return false;
        const icon=children[1],svg=icon.children[0];
        return icon.matches('span[class^="icon-"]')&&!text(icon)&&icon.children.length===1&&
          svg.matches('svg[width="14"][height="14"][viewBox="0 0 14 14"]')&&
          svg.children.length===1&&svg.children[0].matches('path');
      };
      const guard=(point)=>{
        if(p.platform!=='douyin'||!document.hidden||document.visibilityState!=='hidden'||
           location.origin!=='https://creator.douyin.com'||!['image','video'].includes(p.media_type)||
           location.pathname!=='/creator-micro/content/post/'+p.media_type||
           !(p.document>0)||performance.timeOrigin!==p.document||!(document.timeline?.currentTime>0)||
           vis('iframe[src*=captcha],[class*=captcha],.verify-dialog,[role=alert],[role=dialog],.semi-modal-content,.semi-toast,.semi-toast-content,.semi-form-field-error-message').length)
          throw Error('抖音日期页面变化或有提示，未提交');
        if(!row||!field?.matches('input.semi-input[placeholder="日期和时间"]')||fieldElement('schedule_time')!==field||
           field.disabled||!/^\d{4}-\d\d-\d\d \d\d:\d\d$/.test(p.slot)||field.value!==p.slot||
           !scheduledRow(row))
          throw Error('抖音定时状态或北京时间不一致，未提交');
        if(heading()!==title||!title.parentElement?.matches('div[class^="title-"]')||
           !titleShape()||title.children.length||title.isContentEditable||
           title.onclick||title.onmousedown||title.onmouseup||
           title.closest('a,button,input,textarea,select,label,[role=button],[role=link],[role=radio],[role=checkbox],[role=switch],[onclick],[tabindex],[contenteditable=true],.semi-popover-wrapper')||
           getComputedStyle(title).cursor==='pointer'||getComputedStyle(title).opacity!=='1'||panel.contains(title))
          throw Error('无法确认抖音发布时间静态标题，未提交');
        const b=title.getBoundingClientRect(),x=(b.left+b.right)/2,y=(b.top+b.bottom)/2;
        if(b.width<=0||b.height<=0||x<0||y<0||x>=innerWidth||y>=innerHeight||
           (point&&(x!==point.clientX||y!==point.clientY))||document.elementFromPoint(x,y)!==title)
          throw Error('抖音发布时间标题被遮挡，未提交');
        return {clientX:x,clientY:y};
      };
      const point=guard();
      inside('.semi-datepicker');
      if(document.activeElement!==field||panel.contains(field)||!panel.matches('.semi-animated.semi-semi-tooltip-bounceIn')||
         getComputedStyle(panel).opacity!=='1'||panel.getAnimations().some(a=>a.playState!=='finished')||
         text(inside('.semi-datepicker-switch-date'))+' '+text(inside('.semi-datepicker-switch-time'))!==p.slot)
        throw Error('抖音日历或焦点与任务时间不一致，未提交');
      const press=(name,buttons)=>title.dispatchEvent(new MouseEvent(name,
        {view:window,bubbles:true,cancelable:true,composed:true,button:0,buttons,...point}));
      press('mousedown',1);
      guard(point);
      if(document.activeElement===field)HTMLElement.prototype.blur.call(field);
      guard(point);
      if(document.activeElement&&document.activeElement!==document.body)
        throw Error('抖音定时输入未失焦或焦点已变化，未提交');
      press('mouseup',0);
      guard(point);
      return document.activeElement!==field;
    }
    case 'finish_douyin_calendar_exit': {
      // Background tabs can freeze the vendor's already-started exit transition.
      // Finish only that animation. Its owner must remove the actual panel.
      if(p.platform!=='douyin'||!document.hidden||location.origin!=='https://creator.douyin.com'||
         !['image','video'].includes(p.media_type)||location.pathname!=='/creator-micro/content/post/'+p.media_type||
         !p.slot||readField('schedule_time')!==p.slot)throw Error('抖音原发布页或北京时间不一致');
      const wrappers=vis('.semi-popover-wrapper-show').filter(el=>all('.semi-datepicker',el).some(visible));
      if(!wrappers.length)return false;
      const wrapper=one(wrappers,'抖音日期浮层');
      if(!wrapper.classList.contains('semi-semi-tooltip-zoomOut'))return false;
      const animations=wrapper.getAnimations().filter(a=>a.animationName==='semi-tooltip-zoomOut'&&a.effect?.target===wrapper);
      const exit=one(animations,'抖音日期浮层退出动画');
      if(exit.playState!=='running')throw Error('日期浮层未正常退出，未操作其他控件');
      exit.finish();
      return true;
    }
    case 'close_douyin_calendar': {
      if(p.platform!=='douyin')throw Error('平台不匹配');
      // Kept as a read-only compatibility check for Page.schedule(). The
      // Python submit boundary owns the single Escape and validated trigger
      // click, followed by readback of the exact scheduled minute.
      return !douyinCalendarOpen();
    }
    case 'submit_douyin':
    case 'form_control':
    case 'point': {
      const e=findTarget(); if(!e)throw Error('控件未找到');
      if(e.disabled||e.getAttribute('aria-disabled')==='true'||/btn_disabled|option-disabled/.test(e.className))throw Error('官方控件不可用：'+text(e));
      e.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
      const b=e.getBoundingClientRect();
      const left=Math.max(0,b.left),right=Math.min(innerWidth,b.right),top=Math.max(0,b.top),bottom=Math.min(innerHeight,b.bottom);
      if(right<=left||bottom<=top)throw Error('官方控件位于可见区域外，请加宽浏览器窗口后重新核对');
      const x=(left+right)/2,y=(top+bottom)/2;
      const hit=root.elementFromPoint?.(x,y);
      if(!hit||!e.contains(hit))throw Error('官方控件被其他界面遮挡，请先处理官方页面再重新核对');
      if(p.action==='point'&&p.platform==='channels'&&p.button==='发表'&&p.schedule_time!==undefined){
        const n=channelsSchedule();
        const path={image:'/platform/post/finderNewLifeCreate',video:'/platform/post/create'}[p.media_type];
        if(!document.hidden||!n||location.pathname!==path||!n.closed||n.outer!==p.schedule_time||
           n.inner!==n.hour+':'+n.minute||n.date+' '+n.inner!==p.schedule_time||
           radio('定时').length!==1||radio('不定时').length!==1||
           !radio('定时')[0].querySelector('input').checked||radio('不定时')[0].querySelector('input').checked)
          throw Error('视频号定时时间或原生选中项已变化，未点击发表');
      }
      if(p.action==='submit_douyin'){
        if(p.platform!=='douyin'||p.button!=='发布'||e.tagName!=='BUTTON'||text(e)!=='发布'||
           location.origin!=='https://creator.douyin.com'||!location.pathname.startsWith('/creator-micro/content/post')||
           !document.hidden||douyinCalendarOpen()||vis('.semi-modal-content,[role=dialog],.verify-dialog,[class*=captcha],iframe[src*=captcha]').length)
          throw Error('抖音后台发布页面或遮挡状态已变化，未操作发布按钮');
        e.click();
        return true;
      }
      if(p.action==='form_control'){
        const dialogButton=p.dialog && ['确定','取消'].includes(p.button) && e.closest('[role=dialog],.semi-modal-content,.weui-desktop-dialog');
        if(!['channels','douyin'].includes(p.platform)||(p.button&&!dialogButton)||(!p.radio&&/^(发表|发布|定时发表|定时发布)$/.test(text(e))))throw Error('此操作仅用于官方表单');
        if(e.matches('input,textarea'))e.focus();
        const trigger=p.field==='declaration'?e.querySelector('.select-display'):
          p.field==='location'?e.querySelector('.location-name'):
          p.field==='music'?e.querySelector('.music-name,.display-text'):null;
        const control=trigger||e;
        if(p.platform==='douyin' && p.field==='declaration'){
          control.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true}));
          control.dispatchEvent(new MouseEvent('mouseup',{bubbles:true,cancelable:true}));
        }
        control.click();
        return true;
      }
      return {x,y};
    }
    case 'text':inputValue(p.selector?one(vis(p.selector),p.selector):fieldElement(p.field),p.value);return true;
    case 'focus_editor': {
      const e=editor();
      e.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
      e.focus({preventScroll:true});
      if(root.activeElement!==e&&!e.contains(root.activeElement))throw Error('正文框未获得输入焦点，已停止以免改动其他字段');
      if(p.clear){const selection=root.getSelection?.()||window.getSelection();const range=e.ownerDocument.createRange();range.selectNodeContents(e);selection.removeAllRanges();selection.addRange(range);}
      return true;
    }
    case 'blur_editor':editor().blur();return true;
    case 'external_repost_selected': {
      const dialog=vis('.semi-modal-content').find(e=>text(e).includes('对作品内容添加声明'));
      if(!dialog)return false;
      const selected=all('label.semi-radio-checked',dialog).map(text);
      return selected.includes('取材站外') && /作者声明[：:]\s*内容来源于\s*站外/.test(text(dialog));
    }
    case 'radio_checked':return radio(p.value).some(e=>e.querySelector('input').checked);
    case 'read_field':return readField(p.field);
    case 'topic_exists':return vis('[class*=tag-hash-view-name]').some(e=>text(e)===p.value);
    case 'options': {
      if(p.platform==='douyin'&&p.field==='activity')return [{label:'不参与活动',detail:'不参与活动'},...vis('[class*=activity-right]').map(e=>({label:text(e.querySelector('[class^=title-]')),detail:text(e)}))];
      if(p.platform==='douyin'&&p.field==='music')return vis('[class^=song-name]').map(e=>({label:text(e),detail:text(e.closest('[class^=song-info]'))}));
      const selectors=p.platform==='channels'?'.option-item,.mark-tag-option,.bgm-item-wrap,.no-add-wrap':'.semi-select-option,[role=option]';
      const scopes={location:'.location-filter-wrap',collection:'.post-album-wrap .filter-wrap',activity:'.activity-filter-wrap',declaration:'.mark-tag-options',music:'.post-with-link:has(.bgm-form-content-wrap) .link-list-options'};
      const scope=p.platform==='channels'&&scopes[p.field]?root.querySelector(scopes[p.field]):root;
      return all(selectors,scope||root).filter(visible).filter(e=>e.getAttribute('aria-disabled')!=='true'&&!e.classList.contains('semi-select-option-disabled')).map(e=>({label:text(e.querySelector('.name,.option-main,.song-info .title,.wordings'))||text(e).split('\n')[0],detail:text(e)})).filter(e=>e.label&&!/^(未搜索到相关位置|暂无数据|暂无结果|加载中[.…]*)$/.test(e.label));
    }
    case 'snapshot': {
      const body=root.querySelector('body')||root.body||root;
      const radios=vis('label').filter(e=>e.querySelector('input[type=radio]:checked,input[type=checkbox]:checked')).map(text);
      const fields={}; for(const key of ['title','short_title','schedule_time','location','collection','declaration','activity','music','hotspot'])fields[key]=readField(key);
      const ed=vis('[contenteditable]').find(e=>e.getAttribute('contenteditable')!=='false');
      if(p.platform==='channels'&&radios.includes('定时'))fields.schedule_native=channelsSchedule();
      fields.declaration_detail=text(root.querySelector('.mark-tag-summary'));
      fields.content=ed?clean(ed.innerText):null;
      if(ed&&p.platform==='douyin'&&ed.querySelector('[data-mention=activity]'))fields.content=all('.ace-line',ed).map(line=>{const copy=line.cloneNode(true);copy.querySelectorAll('[data-mention=activity]').forEach(e=>e.remove());return clean(copy.textContent);}).join('\n');
      fields.tags=ed?all('[data-mention="#"],[data-type=topic],a',ed).map(text):[];
      const images=p.platform==='douyin'?vis('div[draggable=true][class*="img-"]'):vis('.thumb-item');
      let video=vis('video').at(0);
      // 创作者中心首页的教学和推荐视频不是本地上传，不能据此判为草稿。
      if(p.platform==='douyin'&&location.pathname==='/creator-micro/home'&&!ed&&!images.length&&
         !vis('input[type=file]').length&&!fields.title&&!fields.short_title) video=null;
      if(!video&&p.platform==='douyin'&&/重新上传/.test(text(body))){
        // 抖音改版后视频预览不再渲染 <video>，只剩官方“重新上传”和封面预览图。
        const bg=vis('[class*=preview-cover-bg],[class*=preview-container] img,[class*=uploaderWrapper] img')
          .map(e=>{const s=getComputedStyle(e).backgroundImage;return s&&s!=='none'?s:(e.currentSrc||e.src||'');}).find(Boolean)||'';
        if(bg)video={src:bg,duration:null,preview:true};
      }
      const media=images.map(e=>{const bg=getComputedStyle(e).backgroundImage;return bg&&bg!=='none'?bg:(e.querySelector('img')?.getAttribute('src')||'');});
      const media_ready=images.length>0&&images.every((e,i)=>media[i]&&!/^(none|data:)/.test(media[i])&&!e.querySelector('[class*=loading],[class*=progress]')&&Array.from(e.querySelectorAll('img')).every(img=>img.complete&&img.naturalWidth>0));
      const errors=vis('.semi-form-field-error-message,.weui-desktop-form__tips_error').map(text).filter(Boolean);
      errors.push(...vis('[role=alert],.semi-toast,.weui-desktop-toast').map(text).filter(t=>/失败|错误|不支持|不可|超过|限制|频繁|验证|未完成/.test(t)));
      const risky=vis('iframe[src*=captcha],[class*=captcha],.verify-dialog').length>0||errors.some(t=>/安全验证|验证码|频繁|账号异常|限制发布|请先登录/.test(t))||/为确保是本人操作|接收短信验证码|选择其他验证方式/.test(text(body));
      const buttons=vis('button').map(e=>({text:text(e),disabled:!!e.disabled||/btn_disabled/.test(e.className)}));
      const account=p.platform==='douyin'?(text(document.querySelector('[class*=author-name]'))||text(document.querySelector('[class*=nickname]'))||document.body.innerText.match(/(?:预览图文|预览封面\/标题)\n@([^\n]+)/)?.[1]||'') : text(document.querySelector('.account-info .name'));
      const kind=()=>{
        if(p.platform!=='douyin')return location.pathname.includes('image')||location.pathname.includes('NewLifeCreate')?'image':'video';
        if(location.pathname.includes('image'))return 'image';
        // Douyin now serves 视频/图文/全景/文章 from one upload page; the active tab decides.
        const tabs=vis('[class*=tab-item]').filter(e=>/发布视频|发布图文|发布全景视频|发布文章/.test(text(e)));
        const active=tabs.find(e=>/active/.test(e.className));
        if(active){const t=text(active);if(t.includes('图文'))return 'image';if(t.includes('视频'))return 'video';}
        const images=vis('input[type=file][accept*="image"]'),videos=vis('input[type=file][accept*="video"]');
        return images.length&&!videos.length?'image':'video';
      };
      const calendar=p.platform==='douyin'&&document.hidden&&radios.includes('定时发布')
        ? {calendar_document:performance.timeOrigin} : {};
      return {...calendar,url:location.origin+location.pathname,media_type:kind(),ready:!!ed,account,fields,radios,image_count:images.length,media,media_ready,video:video?{src:video.currentSrc||video.src,preview:!!video.preview,duration:Number.isFinite(video.duration)?video.duration:null}:null,errors,risky,buttons,has_private:vis('label').some(e=>text(e)==='仅自己可见'),cover:coverState(),summary:text(body).slice(0,8500)};
    }
    case 'management': {
      // 抖音作品管理改版后卡片类名是 creator-work-card-*，老选择器匹配不到任何作品，
      // 会让「已发布」永远核不出来。新老类名都收，并去掉被卡片包含的子节点。
      const selector=p.platform==='channels'?'.post-feed-item,.feed-item,.feed-card':'[class*=creator-work-card],[class^=video-card-content-],[class*=video-card-v2],[class*=content-item],[class*=content-card]';
      const raw=vis(selector);
      const cards=raw.filter(e=>!raw.some(other=>other!==e&&other.contains(e)));
      let albumTotal, videoTotal;
      if(p.platform==='channels'&&p.capture_video){
        const body=root.querySelector('body')||root.body||root;
        const counts=text(body).split('\n').map(line=>line.trim().match(/^视频[ \t]*[(（]([1-9]\d*)[)）]$/)).filter(Boolean);
        if(counts.length===1)videoTotal=Number(counts[0][1]);
      }
      if(p.platform==='channels'&&p.capture_album){
        const body=root.querySelector('body')||root.body||root;
        const counts=[...text(body).matchAll(/^图文[ \t]*[(（]([1-9]\d*)[)）]$/gm)];
        if(counts.length===1)albumTotal=Number(counts[0][1]);
      }
      return cards.map(e=>{
        let post=e.__vue__?.$props?.post||{};
        if(p.platform==='douyin'){
          let fiber=e[Object.keys(e).find(k=>k.startsWith('__reactFiber'))];
          for(let i=0;fiber&&i<6;i++,fiber=fiber.return){
            const data=fiber.memoizedProps?.data;
            if(data?.aweme_id){post=data;break;}
          }
        }
        const title=clean(post.item_title)||text(e.querySelector('[class^=info-title-text-]'))||text(e.querySelector('.post-title,[class*=title]'));
        const links=Array.from(e.querySelectorAll('a[href]')).map(a=>a.href).filter(url=>/^https:\/\//.test(url)&&/\/(?:explore|discovery\/item|video|share\/post)\//.test(new URL(url).pathname));
        let url=links[0]||'';
        if(p.platform==='douyin'&&post.share_url){
          try{const share=new URL(post.share_url);if(share.protocol==='https:'&&/\/(?:video|share\/(?:video|note))\/\d+\/?$/.test(share.pathname))url=share.origin+share.pathname;}catch{}
        }
        // 视频号图文卡片的 desc 可能为结构对象。不能把 "[object Object]"
        // 当成用户正文，只有官方确实展示的文字才参与标题和预约分钟核对。
        const description=(typeof post.desc==='string'?clean(post.desc):'')||
          text(e.querySelector('.post-desc,.feed-desc,[class^=info-desc-]'));
        const statusNodes=all('[class^=info-status-],.post-status,.feed-status,[class*=visibility],[class*=permission]',e).filter(visible);
        let status=Array.from(new Set(statusNodes.map(text))).join('\n');
        if(!status&&p.platform==='douyin')status=text(e.querySelector('[class^=info-status-]'));
        const status_source=status?'label':'card';
        if(!status&&p.platform==='channels'){
          status=text(e);
          for(const part of new Set([title,description].filter(Boolean).sort((a,b)=>b.length-a.length)))status=status.replace(part,'\n');
        }
        const id=String(post.objectId||post.aweme_id||e.getAttribute('data-id')||'');
        let native_visibility;
        if(p.platform==='douyin'&&post.status&&typeof post.status==='object'){
          // Export only permission indicators from this work. An incomplete
          // or contradictory record must not look like a legacy label-only card.
          const flags=post.status;
          if(['is_private','self_see','private_status'].some(k=>k in flags)){
            const {is_private,self_see,private_status}=flags;
            const sameWork=id&&id===String(post.aweme_id)&&
              (!('aweme_id' in flags)||String(flags.aweme_id)===id);
            native_visibility=sameWork&&typeof is_private==='boolean'&&typeof self_see==='boolean'&&
              Number.isSafeInteger(private_status)?{is_private,self_see,private_status}:null;
          }
        }
        const album=p.platform==='channels'&&p.capture_album?channelsAlbum(post):undefined;
        const channels_video=p.platform==='channels'&&p.capture_video?channelsVideo(post):undefined;
        return {title,description,text:text(e),id,album,album_total:post.objectId===id?albumTotal:undefined,
          channels_video,video_total:post.objectId===id?videoTotal:undefined,
          native_visibility,created_at:Number(post.createTime||post.create_time||0),native_status:p.platform==='channels'?post.status:undefined,status_text:status.trim(),status_source,url};
      });
    }
    case 'select_editor': {
      const e=editor();e.focus();
      const range=document.createRange();range.selectNodeContents(e);
      const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
      return true;
    }
    case 'dismiss_guidance': {
      if(p.platform==='douyin'&&document.body.innerText.includes('Hi，我是发文助手')){
        const button=vis('button[class*=customOkBtn]').find(e=>text(e)==='完成');
        if(button){button.click();return true;}
      }
      return false;
    }
    case 'identity': {
      // Only a stable operator ID; a nickname, user-editable handle or unsafe JSON number cannot identify an account.
      const stable=value=>{
        if(Number.isSafeInteger(value)&&value>0)return String(value);
        return typeof value==='string' && /^[a-zA-Z0-9_.@-]{1,160}$/.test(value) && value!=='0' ? value : '';
      };
      if (p.platform==='douyin') {
        const response=await fetch('/aweme/v1/creator/user/info/',{cache:'no-store',credentials:'same-origin'});
        if(!response.ok)throw Error('无法读取抖音账号身份，请重新登录');
        const result=await response.json(),user=result.user_profile||{};
        if(result.status_code != null && Number(result.status_code)!==0) throw Error('无法核对抖音账号，请在官方页面确认登录和权限');
        const stringId=stable(user.uid_str), numericId=stable(user.uid);
        if(stringId && numericId && stringId!==numericId) return {account_id:'',conflict:true};
        let id=stringId||numericId;
        // 部分创作者中心账号只返回不透明的用户标识。只在 UID 字段均缺失时使用其摘要，
        // 不保存原值，不以展示号或昵称兜底，也不将旧绑定静默转换为新账号。
        if(!id && user.uid == null && user.uid_str == null &&
           typeof user.secret_id==='string' && /^[A-Za-z0-9._=-]{12,256}$/.test(user.secret_id) &&
           user.secret_id!==user.unique_id && !/^0+$/.test(user.secret_id)){
          const data=new TextEncoder().encode('douyin:creator:profile:'+user.secret_id);
          const digest=await crypto.subtle.digest('SHA-256',data);
          id='dy_'+Array.from(new Uint8Array(digest),x=>x.toString(16).padStart(2,'0')).join('');
        }
        return {account_id:id, account:clean(user.nick_name||user.nickname)};
      }
      const finder=window._store?.userStore?.finder;
      return {account_id:stable(finder?.finderUsername),account:clean(finder?.nickname)};
    }
    default:throw Error('未知页面操作');
  }
}
