// 等级表。scale 的每一档是 [最低分, 等级, 绩点]，从 A 排到 F。

/** 第 i 档的分数段：「86–89」。 */
export const range = (scale, i) => `${scale[i][0]}–${i ? scale[i - 1][0] - 1 : 100}`;

/** 每个等级有哪些课。末尾空着的等级不要，中间连着空的合成一档：「C+ 到 D」。 */
export function byLetter(courses, scale) {
  const all = scale.map(([, name], i) => ({ name, range: range(scale, i), list: courses.filter((c) => c.letter === name) }));
  const levels = [];
  for (const level of all.slice(0, all.findLastIndex(({ list }) => list.length) + 1)) {
    const above = levels.at(-1);
    if (level.list.length || !above || above.list.length) levels.push(level);
    else Object.assign(above, { name: `${above.name.split(' ')[0]} 到 ${level.name}`, range: '' });
  }
  return levels;
}
