(function(){
  const version = new URL(document.currentScript.src).search;
  window.mountOpenRuntime=async function(root){
    if(root.dataset.runtimeMounted)return;
    root.dataset.runtimeMounted='1';
    try{const module=await import('/static/js/open_workbench.js'+version);if(root.isConnected)await module.mount(root);}
    catch(error){const target=root.querySelector('[role="status"]');if(target)target.textContent='加载失败：'+error.message;}
  };
})();
