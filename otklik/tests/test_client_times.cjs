const CatalogOptions=JSON.parse(require('node:child_process').execFileSync(process.env.OTKLIK_TEST_PYTHON||'python3',['-B','-c','import json,catalog_options; print(json.dumps(catalog_options.public()))'],{cwd:require('node:path').join(__dirname,'..'),encoding:'utf8'}));
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const storage=new Map();
const elements=new Map();
function element(id){if(!elements.has(id))elements.set(id,{hidden:false,innerHTML:'',textContent:'',addEventListener(){},focus(){},querySelector(){return element('child');},querySelectorAll(){return []}});return elements.get(id);}
const context=vm.createContext({CatalogOptions,document:{querySelector:element,querySelectorAll:()=>[]},window:{scrollTo(){}},requestAnimationFrame:fn=>fn(),Intl,Date,console,crypto:require('node:crypto'),location:{href:'/',search:''},URLSearchParams,sessionStorage:{getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value)}});
vm.runInContext(fs.readFileSync(require('node:path').join(__dirname,'../static/js/app.js'),'utf8')+`
 const testProfile={id:'test',name:'Тест',initials:'Т',approach:'КПТ',education:'Вуз',experience:3,bio:'Тестовый профиль',local:true,topics:['anxiety'],price:3000,slots:['2099-01-15T09:30:00Z','2099-01-15T11:45:00Z','2099-01-16T09:00:00Z']};
 state.answers={topic:['anxiety'],budget:'5000',gender:'any',time:['any'],age:'any',preferences:'none'};
 testProfile.times=testProfile.slots.map(slotClock);state.person=testProfile;state.days=localDays(testProfile);profile();
 globalThis.output={clock:slotClock(testProfile.slots[0]),days:state.days,html:content.innerHTML};
 state.time='12:30';confirm();globalThis.output.destination=location.href;
 globalThis.output.draft=JSON.parse(sessionStorage.getItem('otklik-booking-draft'));
 globalThis.output.answers=JSON.parse(sessionStorage.getItem('otklik-flow-answers'));
 state.answers.preferences='custom';state.answers.time=['day'];globalThis.output.day=['11:59','12:00','17:30','17:59','18:00'].filter(timeMatches);
 state.answers.time=['evening'];globalThis.output.evening=['17:59','18:00','23:59','00:00'].filter(timeMatches);
 state.answers.time=['morning','evening'];globalThis.output.combined=['05:59','06:00','11:59','12:00','18:00','23:59'].filter(timeMatches);
`,context);
assert.equal(context.output.clock,'12:30');
assert.deepEqual(Array.from(context.output.days[0].times),['12:30','14:45']);
assert.match(context.output.html,/data-time="12:30">12:30/);
assert.match(context.output.html,/data-time="14:45">14:45/);
assert.equal(context.output.destination,'/client#book');
assert.equal(context.output.draft.start_at,'2099-01-15T09:30:00Z');
assert.equal(context.output.draft.psychologist_id,'test');
assert.deepEqual(Array.from(context.output.answers.topic),['anxiety']);
assert.deepEqual(Array.from(context.output.day),['12:00','17:30','17:59']);
assert.deepEqual(Array.from(context.output.evening),['18:00','23:59']);
console.log('Minutes, exact booking timestamp, saved answers and time boundaries verified.');

assert.deepEqual(Array.from(context.output.combined),['06:00','11:59','18:00','23:59']);
