const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const render = require('./render.cjs');

const output = path.resolve(process.argv[2] || path.join(__dirname, 'out', 'skill-checks'));
const media = path.resolve(process.argv[3] || path.join(__dirname, '.cache'));

async function checkCard(id, scenario, change, inspect) {
  const card = JSON.parse(fs.readFileSync(path.join(__dirname, 'examples', 'card-' + id + '.json'), 'utf8'));
  const skill = change(card);
  const input = path.join(output, scenario + '.json');
  fs.writeFileSync(input, JSON.stringify(card, null, 2));
  await render(input, path.join(output, scenario + '.png'), media, async page => {
    const article = page.locator('main article').filter({has: page.locator('h3', {hasText: skill.name})});
    assert.equal(await article.count(), 1);
    assert.equal(await article.locator('h3').textContent(), skill.name);
    await inspect(article, skill);
  });
}

async function main() {
  fs.mkdirSync(output, {recursive: true});
  await checkCard(74, '74-extra-condition', card => {
    const skill = card.skills.find(s => s.annotation?.type === 'lifeScore');
    skill.clauses[1].condition = '编入同属性成员时，' + skill.clauses[1].condition;
    return skill;
  }, async (article, skill) => {
    const rows = article.locator('.effect');
    assert.equal(await rows.count(), skill.clauses.length);
    for (const [i, clause] of skill.clauses.entries()) {
      const condition = rows.nth(i).locator('.condition');
      assert.ok(await condition.isVisible());
      assert.equal(await condition.textContent(), clause.condition);
      assert.deepEqual(await rows.nth(i).locator('.level').allTextContents(), clause.values);
    }
  });
  await checkCard(80, '80-partial-tier-guide', card => {
    const skill = card.skills[1];
    skill.sourceTexts = ['普通得分提升11%', '普通得分提升12%', '普通得分提升13%',
                         '特定条件得分提升14%', '特定条件得分提升15%'];
    skill.clauses = [];
    return skill;
  }, async (article, skill) => {
    const groups = article.locator('.source-group');
    assert.equal(await groups.count(), 5);
    for (const [i, text] of skill.sourceTexts.entries()) {
      const group = groups.nth(i);
      assert.equal(await group.locator('.source-level').innerText(), 'Lv.' + (i + 1));
      assert.equal(await group.locator('.condition').innerText(), text);
      assert.equal(await group.locator('.sequence').count(), 0);
    }
  });
  for (const id of [65, 69]) {
    await checkCard(id, id + '-five-long-tiers', card => {
      const skill = card.skills[1];
      skill.sourceTexts = ['100.0%', '110.0%', '120.0%', '130.0%', '160.0%']
        .map((value, i) => '[简单]5.0秒内得分提升' + (65 + i * 10) + '.0%\n仅由「测试团」成员编队时，得分提升' + value);
      skill.clauses = [];
      delete skill.annotation;
      return skill;
    }, async article => {
      const row = article.locator('.sequence.wide-tiers');
      assert.equal(await row.count(), 1);
      assert.deepEqual(await row.locator('.level').allTextContents(), ['100.0%', '110.0%', '120.0%', '130.0%', '160.0%']);
      const gaps = await row.evaluate(el => {
        const rects = Array.from(el.children, cell => {
          const range = document.createRange();
          range.selectNodeContents(cell);
          return range.getBoundingClientRect();
        });
        return rects.slice(1).map((rect, i) => rect.left - rects[i].right);
      });
      assert.ok(gaps.every(gap => gap >= 4), 'Five tiers must have positive visible gutters.');
    });
  }
  await checkCard(80, '80-single-line', card => {
    const skill = card.skills[1];
    assert.ok(skill.sourceTexts.every(text => text.includes('\n')));
    skill.sourceTexts = skill.sourceTexts.map(text => text.replaceAll('\n', ' '));
    return skill;
  }, async (article, skill) => {
    const groups = article.locator('.source-group');
    assert.equal(await groups.count(), 5);
    for (const [i, text] of skill.sourceTexts.entries()) {
      const group = groups.nth(i);
      const condition = group.locator('.condition');
      assert.ok(await condition.isVisible());
      assert.equal(await group.locator('.source-level').innerText(), 'Lv.' + (i + 1));
      assert.equal(await condition.innerText(), text);
    }
  });
}

main().catch(error => { console.error(error); process.exitCode = 1; });
