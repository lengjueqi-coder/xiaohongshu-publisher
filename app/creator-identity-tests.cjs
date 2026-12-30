const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const source=fs.readFileSync(path.join(__dirname,'static/platform-dom.js'),'utf8');
const read=async user_profile=>{
 const run=vm.runInNewContext('('+source+')',{crypto:require('node:crypto').webcrypto,TextEncoder,document:{querySelector:()=>null},fetch:async()=>({ok:true,json:async()=>({user_profile})})});
 return (await run({action:'identity',platform:'douyin'})).account_id;
};
test('仅有不透明账号标识的抖音用户可核实，同昵称和展示号不能冒用',async()=>{
 const user={secret_id:'example-creator-id-0001',nick_name:'同名',unique_id:'foo'};
 const id=await read(user);
 assert.match(id,/^dy_[0-9a-f]{64}$/);
 assert.equal(id,await read({...user,nick_name:'新昵称',unique_id:'bar'}));
 assert.notEqual(id,await read({...user,secret_id:'example-creator-id-0002'}));
 assert.equal(await read({...user,uid:'39'}),'39');
 for(const bad of [{secret_id:''},{secret_id:'0000000000000000'},{unique_id:user.secret_id},{uid:1e22},{uid:12,uid_str:'13'}])assert.equal(await read({...user,...bad}),'');
});
