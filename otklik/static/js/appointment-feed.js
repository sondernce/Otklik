'use strict';
window.AppointmentFeed = (() => {
  function mount(root,role,session,parameters=()=>({})) {
    let generation=0,next=null,busy=false,loaded=false,restart=false,pinned=null,filterKey=null;
    const base=`/api/${role}/appointments`;
    const url=params=>{const query=new URLSearchParams(params).toString();return base+(query?'?'+query:'');};
    function shell(){
      if(!root.querySelector('[data-feed-cards]'))root.innerHTML='<div data-feed-cards></div><p class="micro" data-feed-status role="status"></p><button type="button" class="text-button" data-feed-more hidden>Загрузить ещё</button>';
      return {cards:root.querySelector('[data-feed-cards]'),status:root.querySelector('[data-feed-status]'),more:root.querySelector('[data-feed-more]')};
    }
    function controls(text=''){
      const elements=shell();elements.status.textContent=text;
      elements.more.hidden=!(next||restart);elements.more.disabled=busy;
      elements.more.textContent=restart?(loaded?'Обновить список':'Повторить загрузку'):'Загрузить ещё';
    }
    function stop(){generation++;next=null;busy=loaded=restart=false;pinned=null;filterKey=null;root.replaceChildren();}
    function query(){const params={...parameters()};if(params.outcome==='all')delete params.outcome;return params;}
    async function refresh(extra=()=>true){
      const current=session();if(!current()||!extra())return;
      const token=++generation,params=query(),key=JSON.stringify(params);
      if(key!==filterKey){pinned=null;filterKey=key;}
      busy=true;controls('Загружаем встречи…');
      const valid=()=>token===generation&&current()&&extra();
      try{
        const data=await BookingUI.api(url(params));if(!valid())return;
        const items=[...data.appointments];
        if(pinned&&!items.some(item=>item.id===pinned)){
          const detail=await BookingUI.api(url({id:pinned}));if(!valid())return;
          const item=detail.appointments[0];
          if(role!=='admin'||!params.outcome||(item?.outcome?.state||'unreported')===params.outcome)items.unshift(...detail.appointments);
          else pinned=null;
        }
        shell().cards.innerHTML=BookingUI.cards(items,role);
        next=data.next_cursor||null;loaded=true;restart=false;controls();
      }catch(error){if(valid()){restart=true;controls(error.message);}}
      finally{if(valid()){busy=false;const text=shell().status.textContent;controls(text);}}
    }
    async function more(){
      if(busy)return;if(restart||!loaded)return refresh();if(!next)return;
      const current=session(),token=++generation,params={...query(),cursor:next};
      if(!current())return;busy=true;controls('Загружаем встречи…');
      const valid=()=>token===generation&&current();
      try{
        const data=await BookingUI.api(url(params));if(!valid())return;
        const cards=shell().cards;
        const known=new Set([...cards.querySelectorAll('[data-appointment]')].map(item=>item.dataset.appointment));
        const fresh=data.appointments.filter(item=>!known.has(item.id));
        if(fresh.length){
          cards.insertAdjacentHTML('beforeend',BookingUI.cards(fresh,role));
          const first=cards.querySelector(`[data-appointment="${CSS.escape(fresh[0].id)}"]`);
          first.tabIndex=-1;first.focus({preventScroll:true});first.scrollIntoView({block:'nearest'});
        }
        next=data.next_cursor||null;restart=false;controls();
      }catch(error){if(valid()){restart=error.status===409;controls(error.message);}}
      finally{if(valid()){busy=false;const text=shell().status.textContent;controls(text);}}
    }
    async function open(id,extra=()=>true){
      const current=session();if(!current()||!extra())return;
      const token=++generation;busy=true;controls();
      const valid=()=>token===generation&&current()&&extra();
      try{
        const data=await BookingUI.api(url({id}));if(!valid())return;
        const item=data.appointments[0];if(!item)throw Error('Встреча недоступна.');
        const cards=shell().cards;
        let card=cards.querySelector(`[data-appointment="${CSS.escape(id)}"]`);
        if(card)card.outerHTML=BookingUI.cards([item],role);
        else {if(!cards.querySelector('[data-appointment]'))cards.replaceChildren();cards.insertAdjacentHTML('afterbegin',BookingUI.cards([item],role));}
        pinned=id;card=cards.querySelector(`[data-appointment="${CSS.escape(id)}"]`);
        card.tabIndex=-1;card.focus({preventScroll:true});card.scrollIntoView({block:'nearest'});
        return card;
      }catch(error){if(valid()){controls(error.message);throw error;}}
      finally{if(valid()){busy=false;const text=shell().status.textContent;controls(text);}}
    }
    root.addEventListener('click',event=>{
      if(event.target.closest('[data-feed-more]'))more();
      const action=event.target.closest('[data-booking-action]');
      if(action)pinned=action.closest('[data-appointment]').dataset.appointment;
    });
    return {refresh,open,stop};
  }
  return {mount};
})();
