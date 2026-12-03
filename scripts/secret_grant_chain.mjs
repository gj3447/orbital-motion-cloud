// Grant/revocation chain for OMC secret delivery: a disposable local EVM whose
// state is kept in an owner-only checkpoint. One command starts Anvil in its
// own network namespace, applies one request and stops; there is no daemon.
// The granter signs with its own key file; Anvil's public dev keys are unused.
import {createRequire} from 'node:module';
import {spawn} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {closeSync,constants,existsSync,fstatSync,fsyncSync,lstatSync,mkdtempSync,openSync,readFileSync,
 readlinkSync,realpathSync,renameSync,rmSync,watch,writeFileSync,chmodSync} from 'node:fs';
import {dirname,join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const ROOT=resolve(dirname(fileURLToPath(import.meta.url)),'..');
// The EVM toolchain is the one metahumocoin already installs; it is not vendored here.
const RUNTIME=resolve(process.env.OMC_EVM_RUNTIME||resolve(ROOT,'../metahumocoin'));
const CHAIN_ID=31338;
const HEX32=/^0x[0-9a-f]{64}$/;
function runtime(){
 const manifest=join(RUNTIME,'package.json'),anvil=join(RUNTIME,'node_modules/@foundry-rs/anvil-linux-amd64/bin/anvil');
 if(!existsSync(manifest)||!existsSync(anvil))throw Error('NOT_HYDRATED: EVM toolchain missing at '+RUNTIME);
 const req=createRequire(manifest);
 return {ethers:req('ethers'),solc:req('solc'),anvil};
}
export function compile(solc){
 const source=readFileSync(resolve(ROOT,'contracts/SecretGrant.sol'),'utf8');
 const input={language:'Solidity',sources:{'SecretGrant.sol':{content:source}},settings:{
  optimizer:{enabled:true,runs:200},evmVersion:'shanghai',outputSelection:{'*':{'*':['abi','evm.bytecode.object']}}}};
 const result=JSON.parse(solc.compile(JSON.stringify(input)));
 const errors=(result.errors||[]).filter(e=>e.severity==='error');
 if(errors.length)throw Error(errors.map(e=>e.formattedMessage).join('\n'));
 return result.contracts['SecretGrant.sol'].SecretGrant;
}
function atomic(path,text){
 const next=path+'.'+randomUUID()+'.next';
 const fd=openSync(next,constants.O_WRONLY|constants.O_CREAT|constants.O_EXCL|constants.O_NOFOLLOW,0o600);
 try{writeFileSync(fd,text);fsyncSync(fd);}finally{closeSync(fd);}
 renameSync(next,path);const dir=openSync(dirname(path),'r');try{fsyncSync(dir);}finally{closeSync(dir);}
}
function privateDirectory(path){
 const resolved=resolve(path),s=lstatSync(resolved);
 if(!s.isDirectory()||s.isSymbolicLink()||realpathSync(resolved)!==resolved||s.uid!==process.getuid()||(s.mode&0o077)!==0)
  throw Error('Owner-only state directory required');
 return resolved;
}
function privateFile(path,limit){
 const fd=openSync(path,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
 try{
  const s=fstatSync(fd);
  if(!s.isFile()||s.uid!==process.getuid()||(s.mode&0o077)!==0||s.size>limit)throw Error('Owner-only regular file required');
  return readFileSync(fd,'utf8');
 }finally{closeSync(fd);}
}
async function withChain(directory,work){
 if(process.platform!=='linux'||process.arch!=='x64')throw Error('Linux x64 only');
 const {ethers,solc,anvil}=runtime();
 directory=privateDirectory(directory);
 const ipcDirectory=mkdtempSync(join(privateDirectory(`/run/user/${process.getuid()}`),'omc-secret-anvil-'));
 const ipcPath=join(ipcDirectory,'rpc.sock');
 // Anvil cannot disable TCP, so it runs in a private network namespace and is
 // reached only through this owner-only Unix socket.
 const child=spawn('/usr/bin/unshare',['--user','--map-root-user','--net','--',anvil,'--host','127.0.0.1','--port','0',
  '--ipc',ipcPath,'--chain-id',String(CHAIN_ID),'--hardfork','shanghai','--threads','2','--accounts','1','--no-cors'],
  {stdio:['ignore','pipe','pipe']});
 let diagnostics='',provider;child.stderr.on('data',d=>{diagnostics=(diagnostics+d).slice(-800);});
 const stop=async()=>{
  provider?.destroy();
  if(child.exitCode===null&&child.signalCode===null)await new Promise(done=>{
   const timer=setTimeout(()=>child.kill('SIGKILL'),2000);child.once('exit',()=>{clearTimeout(timer);done();});child.kill('SIGTERM');});
  rmSync(ipcDirectory,{recursive:true,force:true});
 };
 try{
  await new Promise((done,fail)=>{
   const timer=setTimeout(()=>fail(Error('Anvil startup timed out')),8000);let output='';
   child.on('error',e=>{clearTimeout(timer);fail(e);});
   child.once('exit',()=>{clearTimeout(timer);fail(Error('Anvil exited: '+diagnostics));});
   child.stdout.on('data',d=>{output=(output+d).slice(-2000);if(/Listening on 127\.0\.0\.1:\d+/.test(output)){clearTimeout(timer);done();}});
  });
  if(readlinkSync('/proc/self/ns/net')===readlinkSync(`/proc/${child.pid}/ns/net`))throw Error('Anvil network isolation was not established');
  await new Promise((done,fail)=>{
   const finish=e=>{clearTimeout(timer);events.close();e?fail(e):done();};
   const check=()=>{if(existsSync(ipcPath)&&lstatSync(ipcPath).isSocket())finish();};
   const events=watch(ipcDirectory,{persistent:false},check),timer=setTimeout(()=>finish(Error('IPC startup timed out')),5000);check();
  });
  chmodSync(ipcPath,0o600);
  provider=new ethers.IpcSocketProvider(ipcPath,CHAIN_ID,{staticNetwork:true,cacheTimeout:-1});
  const path=join(directory,'chain.json'),keyPath=join(directory,'granter.key');
  const checkpoint=lstatSync(path,{throwIfNoEntry:false})?JSON.parse(privateFile(path,64*1024*1024))
   :{schema:'omc-secret-grant-chain/1',chain_id:CHAIN_ID,state:null,contract:null};
  if(checkpoint.schema!=='omc-secret-grant-chain/1'||checkpoint.chain_id!==CHAIN_ID)throw Error('Unknown checkpoint');
  if(checkpoint.state)await provider.send('anvil_loadState',[checkpoint.state]);
  if(!lstatSync(keyPath,{throwIfNoEntry:false})){
   if(checkpoint.contract)throw Error('Granter key missing for an existing chain');
   const fd=openSync(keyPath,constants.O_WRONLY|constants.O_CREAT|constants.O_EXCL|constants.O_NOFOLLOW,0o600);
   try{writeFileSync(fd,ethers.Wallet.createRandom().privateKey+'\n');fsyncSync(fd);}finally{closeSync(fd);}
  }
  const granter=new ethers.Wallet(privateFile(keyPath,200).trim(),provider);
  const built=compile(solc);
  const save=async()=>{checkpoint.state=await provider.send('anvil_dumpState',[]);atomic(path,JSON.stringify(checkpoint));};
  const transact=async send=>{
   const block=await provider.getBlock('latest');
   await provider.send('evm_setNextBlockTimestamp',[Math.max(Math.floor(Date.now()/1000),block.timestamp+1)]);
   const receipt=await (await send()).wait(1,15000);
   if(receipt.status!==1)throw Error('EVM transaction failed');
   await save();return receipt;
  };
  await provider.send('anvil_setBalance',[granter.address,'0x56BC75E2D63100000']);
  if(!checkpoint.contract){
   const factory=new ethers.ContractFactory(built.abi,'0x'+built.evm.bytecode.object,granter);
   const block=await provider.getBlock('latest');
   await provider.send('evm_setNextBlockTimestamp',[Math.max(Math.floor(Date.now()/1000),block.timestamp+1)]);
   const deployed=await factory.deploy();await deployed.waitForDeployment();
   checkpoint.contract={address:await deployed.getAddress(),granter:granter.address};await save();
  }
  if(checkpoint.contract.granter!==granter.address)throw Error('Granter key does not match the chain');
  const contract=new ethers.Contract(checkpoint.contract.address,built.abi,granter);
  return await work({ethers,provider,contract,granter,checkpoint,transact,built});
 }finally{await stop();}
}
function shape(id,g,now){
 const granted=Number(g.grantedAt),expires=Number(g.expiresAt),revoked=Number(g.revokedAt);
 const status=!granted?'MISSING':revoked?'REVOKED':now>=expires?'EXPIRED':'ACTIVE';
 return {id,status,granter:g.granter,recipient:g.recipient,commitment:g.commitment,job:g.job,
  granted_at:granted,expires_at:expires,revoked_at:revoked};
}
export async function execute(directory,request){
 const hex=(name)=>{const v=request[name];if(typeof v!=='string'||!HEX32.test(v))throw Error('Invalid '+name);return v;};
 if(request.action==='address'){
  const {ethers}=runtime();
  if(typeof request.public_key!=='string'||!/^04[0-9a-f]{128}$/.test(request.public_key))throw Error('Invalid public_key');
  return {address:ethers.computeAddress('0x'+request.public_key)};
 }
 return withChain(directory,async chain=>{
  const {ethers,contract,checkpoint,transact,provider}=chain;
  const registry={chain_id:CHAIN_ID,address:checkpoint.contract.address,granter:checkpoint.contract.granter};
  const now=()=>Math.floor(Date.now()/1000);
  if(request.action==='init')return {registry};
  if(request.action==='grant'){
   const id=hex('id');
   if(!ethers.isAddress(request.recipient)||!Number.isSafeInteger(request.expires_at))throw Error('Invalid grant');
   const current=shape(id,await contract.read(id),now());
   const same=current.status!=='MISSING'&&current.recipient===ethers.getAddress(request.recipient)
    &&current.commitment===hex('commitment')&&current.job===hex('job')&&current.expires_at===request.expires_at;
   // A repeated identical request returns the recorded grant; it is not a second grant.
   if(current.status!=='MISSING'){if(!same)throw Error('Grant id already used with different terms');return {registry,grant:current,replayed:true};}
   await transact(()=>contract.grant(id,request.recipient,hex('commitment'),hex('job'),request.expires_at));
   return {registry,grant:shape(id,await contract.read(id),now()),replayed:false};
  }
  if(request.action==='revoke'){
   const id=hex('id'),current=shape(id,await contract.read(id),now());
   if(current.status==='MISSING')throw Error('Unknown grant');
   if(!current.revoked_at)await transact(()=>contract.revoke(id,hex('reason')));
   return {registry,grant:shape(id,await contract.read(id),now()),replayed:Boolean(current.revoked_at)};
  }
  if(request.action==='state')return {registry,grant:shape(hex('id'),await contract.read(hex('id')),now())};
  if(request.action==='log'){
   const events=[];
   for(const name of ['Granted','Revoked'])for(const e of await contract.queryFilter(contract.filters[name](),0,'latest')){
    const block=await provider.getBlock(e.blockNumber);
    events.push({event:name,block:e.blockNumber,time:block.timestamp,id:e.args.id,granter:e.args.granter,
     ...(name==='Granted'?{recipient:e.args.recipient,job:e.args.job,expires_at:Number(e.args.expiresAt)}:{reason:e.args.reason})});
   }
   events.sort((a,b)=>a.block-b.block);
   return {registry,events};
  }
  throw Error('Unknown action');
 });
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url)){
 try{
  const request=JSON.parse(readFileSync(0,'utf8'));
  process.stdout.write(JSON.stringify(await execute(process.argv[2],request))+'\n');
 }catch(error){process.stderr.write(String(error.message||error).slice(0,600)+'\n');process.exit(1);}
}
