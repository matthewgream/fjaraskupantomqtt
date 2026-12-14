#!/usr/bin/env node

// -----------------------------------------------------------------------------------------------------------------------------------------
// hood: the cooker hood, through fjaraskupantomqtt - a huustool tool, and on its own: ./hood.js <command>.
//
//   hood [status]                         the bridge, its Bluetooth, the hood (heard, how strongly), its filters
//   hood state                            its fan, light, venting, filters
//   hood fan <0-8|up|down|off>            its fan
//   hood light <on|off|0-100>             its light: on, off, or on at a level
//   hood aftercooking <off|auto|1-8>      the fan kept on for a while, then off: by itself, or at a speed
//   hood venting <0-59|off>               the fan on low for so many minutes of each hour
//   hood filter <grease|carbon>           cleaned, or changed: its "full" put out
//   hood events                           follow what happens, live (fjaraskupan/events)
// -----------------------------------------------------------------------------------------------------------------------------------------

'use strict';

const PREFIX = 'fjaraskupan';
const HOOD_TIMEOUT = 40000; // the bridge gives the hood 30 s

async function state(ctx) {
    return [...(await ctx.snapshot([`${PREFIX}/state`])).values()].map((m) => m.value).find((v) => v && typeof v === 'object');
}

function describe(s) {
    return [
        s.fan ? `fan ${s.fan}` : 'fan off',
        s.light ? `light ${s.dim} %` : 'light off',
        s.after_cooking ? `after cooking${s.after_cooking_fan ? ` at ${s.after_cooking_fan}` : ''}` : '',
        s.venting ? `venting ${s.venting} min an hour` : '',
        `grease filter ${s.grease_filter}`,
        s.carbon_filter === 'none' ? '' : `carbon filter ${s.carbon_filter}`,
    ]
        .filter(Boolean)
        .join(', ');
}

async function status(ctx) {
    const [{ checks, ping }, s] = await Promise.all([ctx.bridgeStatus(module.exports), state(ctx)]);
    const { bluetooth, hood } = ping?.link || {};
    if (bluetooth) checks.push({ what: 'bluetooth', level: bluetooth.ok ? 'ok' : 'bad', text: bluetooth.ok ? 'listening' : `not listening${bluetooth.error ? `: ${bluetooth.error}` : ''}` });
    if (hood) checks.push({ what: 'hood', level: hood.ok ? 'ok' : 'bad', text: hood.ok ? `heard, ${hood.rssi} dBm [${hood.address}]` : 'not heard' });
    if (s) {
        const full = [s.grease_filter, s.carbon_filter].includes('full');
        checks.push({ what: 'state', level: full ? 'warn' : 'ok', text: `${describe(s)} (${ctx.fmt.since(s.ts)})` });
    }
    return checks;
}

const whole = (word) => (/^\d+$/.test(word || '') ? Number(word) : undefined);

// a command of the hood's: its word made into the request's arguments
function command(name, op, help, usage, args) {
    const bad = () => {
        throw new Error(`${name} ${usage}`);
    };
    return {
        help,
        usage,
        write: true,
        run: (ctx, words) => ctx.request(PREFIX, op, args((words[0] || '').toLowerCase()) || bad(), { timeout: HOOD_TIMEOUT }),
        show: (ctx, r) => ctx.print(describe(r)),
    };
}

module.exports = {
    name: 'hood',
    title: 'the cooker hood',
    order: 65,
    bridge: { prefix: PREFIX, name: 'fjaraskupantomqtt', host: 'huuscon', requests: true },
    topics: [`${PREFIX}/#`],
    status,
    commands: {
        state: {
            help: 'its fan, light, venting, filters',
            run: state,
            show: (ctx, s) => ctx.print(s ? `${describe(s)} (${ctx.fmt.since(s.ts)})` : `nothing on ${PREFIX}/state`),
        },
        fan: command('fan', 'fan', 'its fan', '<0-8|up|down|off>', (w) => (w === 'up' ? { step: 1 } : w === 'down' ? { step: -1 } : w === 'off' ? { speed: 0 } : whole(w) !== undefined && { speed: whole(w) })),
        light: command('light', 'light', 'its light: on, off, or on at a level', '<on|off|0-100>', (w) => (w === 'on' || w === 'off' ? { on: w === 'on' } : whole(w) !== undefined && { dim: whole(w) })),
        aftercooking: command('aftercooking', 'after_cooking', 'the fan kept on for a while, then off', '<off|auto|1-8>', (w) => (w === 'off' || w === 'auto' ? { mode: w } : whole(w) !== undefined && { mode: 'manual', speed: whole(w) })),
        venting: command('venting', 'venting', 'the fan on low for so many minutes of each hour', '<0-59|off>', (w) => (w === 'off' ? { minutes: 0 } : whole(w) !== undefined && { minutes: whole(w) })),
        filter: command('filter', 'filter_reset', 'cleaned, or changed: its "full" put out', '<grease|carbon>', (w) => (w === 'grease' || w === 'carbon') && { filter: w }),
        events: {
            help: 'follow what happens, live (--for <seconds>)',
            run: async (ctx) => {
                await ctx.watch([`${PREFIX}/events`], (m) => {
                    const e = m.value || {};
                    if (ctx.json) return ctx.print(JSON.stringify(e));
                    const { type, ts, was, ...rest } = e;
                    const what = type === 'request' ? `request refused: ${e.error}` : `${type} ${rest[type]}${was !== undefined ? ` (was ${was})` : ''}`;
                    ctx.print(`${ctx.fmt.clock(ts || m.t)}  ${what}`);
                });
            },
        },
    },
};

if (require.main === module) require('./include/huustool-lib.js').standalone(module.exports);
