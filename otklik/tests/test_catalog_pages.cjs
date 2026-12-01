'use strict';
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const stub={addEventListener(){},focus(){}};
let response={profiles:[]};
const context=vm.createContext({
  document:{querySelector:()=>stub,querySelectorAll:()=>[]},window:{},location:{search:''},
  sessionStorage:{getItem:()=>null},Intl,Date,URLSearchParams,
  HttpAPI:{request:async()=>response},
});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/js/app.js'),'utf8'),context);
const person={id:'test',name:'Тест',bio:'Описание',approach:'КПТ',education:'Вуз',initials:'Т',topics:['anxiety'],price:3000};
(async()=>{
  response={profiles:[{...person,slots:['2000-01-01T12:00:00+00:00']}],next_cursor:'next'};
  let result=await vm.runInContext("loadProfiles({time:'any'})",context);
  assert.equal(result.profiles.length,0,'A page received after its last slot expired must stay renderable');
  assert.equal(result.next_cursor,'next');
  response={profiles:[{...person,slots:['2000-01-01T12:00:00+03:00','2099-01-01T18:00:00+03:00']}]};
  result=await vm.runInContext("loadProfiles({time:'day'})",context);
  assert.equal(result.profiles.length,0,'An evening slot cannot replace an expired matching daytime slot');
  result=await vm.runInContext("loadProfiles({time:'evening'})",context);
  assert.equal(result.profiles.length,1);
  result=await vm.runInContext("loadProfiles({id:'test'})",context);
  assert.equal(result.profiles.length,1,'Repeat booking does not inherit the previous time filter');
  console.log('Expired slots, matching time windows and repeat booking verified.');
})().catch(error=>{console.error(error);process.exitCode=1;});
