() => {
 const root=document.querySelector('#sell-field-auctionVideos');
 if(!root)return null;
 const key=Object.keys(root).find(k=>k.startsWith('__reactFiber$')||k.startsWith('__reactInternalInstance$'));
 let f=key&&root[key];
 let top=f;let up=0;while(top?.return&&up++<200)top=top.return;
 const currentRoot=top?.stateNode?.current;
 if(!currentRoot)return {error:'current root not found'};
 const stack=[currentRoot];let current=null,visited=0;
 while(stack.length&&visited++<100000){const node=stack.pop();if(node.stateNode===root){current=node;break;}if(node.sibling)stack.push(node.sibling);if(node.child)stack.push(node.child);}
 if(!current)return {error:'video field absent from current tree',visited};
 f=current;
 for(let n=0;f&&n<9;n++,f=f.return){
  const p=f.memoizedProps||{};
  if(!Array.isArray(p.value))continue;
  const value=JSON.parse(JSON.stringify(p.value,(k,v)=>{
   if(/token|cookie|sign|credential|authorization|security|access.?key|secret|session/i.test(k))return undefined;
   if(typeof v==='string'&&/^(?:https?:)?\/\//.test(v))return v.split('?')[0];
   return v;
  }));
  return {currentTreeResolved:true,visited,component:f.type?.displayName||f.type?.name,field:p.name||p._id||p.id,value,keys:value.map(v=>Object.keys(v))};
 }
 return null;
}
