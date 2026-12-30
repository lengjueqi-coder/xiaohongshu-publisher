const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function openDialog() {
  const source = fs.readFileSync(path.join(__dirname, 'static/distribution.js'), 'utf8');
  const begin = source.indexOf('  function pickRebookSlot(');
  const end = source.indexOf('\n  }\n', begin);
  assert.ok(begin >= 0 && end > begin);
  const field = {focus() {}}, note = {}, cancel = {}, save = {};
  const box = {
    setAttribute() {}, querySelector(q) {return q === 'input' ? field : note;},
    querySelectorAll() {return [cancel,save];}, showModal() {this.open = true;},
    close(value = '') {this.open = false; this.returnValue = value; this.onclose();},
    remove() {this.removed = true;},
  };
  const document = {createElement: () => box, body: {append() {}}};
  const choose = vm.runInNewContext(source.slice(begin,end+4)+'\npickRebookSlot', {document,esc:String});
  const value = choose('2026-12-26','小红书、抖音');
  return {box,field,note,save,cancel,value};
}

test('补排需先核对时间，修改输入会撤销上次的确认', async () => {
  const {box,field,note,save,value} = openDialog();
  assert.ok(box.open);
  assert.match(box.innerHTML,/小红书、抖音/);
  assert.doesNotMatch(box.innerHTML,/视频号/);
  field.value = '24:60';
  save.onclick();
  assert.match(note.textContent,/HH:MM/);
  field.value = '14:30';
  field.oninput();
  save.onclick();
  assert.match(note.textContent,/小红书、抖音.*14:30/);
  assert.equal(save.textContent,'确认保存时间');
  field.value = '14:40';
  field.oninput();
  assert.equal(save.textContent,'核对时间');
  save.onclick();
  assert.ok(box.open);
  save.onclick();
  assert.equal(await value,'2026-12-26 14:40');
  assert.ok(box.removed);
});

test('取消或关闭补排窗口均不保存时间', async () => {
  for (const close of ['cancel','escape']) {
    const {box,field,save,cancel,value} = openDialog();
    field.value = '14:30';
    save.onclick();
    if (close === 'cancel') cancel.onclick(); else box.close();
    assert.equal(await value,null);
    assert.ok(box.removed);
  }
});
