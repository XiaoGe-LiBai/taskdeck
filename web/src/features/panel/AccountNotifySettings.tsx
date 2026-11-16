'use client';

import type { PanelAccount } from '@/types/Panel';
import { useActionState, useEffect, useMemo, useState } from 'react';
import { Input, Select } from '@/components/ui/input';
import { saveAccountNotifyAction, testAccountNotifyAction } from '@/features/panel/actions';

type NotifyMode = PanelAccount['notify_mode'];

type NotifyConfig = {
  channel?: string;
  url?: string;
  secret?: string;
  token?: string;
  chat_id?: string;
};

const CHANNELS = [
  ['wecom', '企业微信'],
  ['dingtalk', '钉钉'],
  ['feishu', '飞书'],
  ['bark', 'Bark'],
  ['serverchan', 'Server 酱'],
  ['telegram', 'Telegram'],
  ['webhook', '通用 Webhook'],
] as const;

const resultClass = (state: string) => state.startsWith('error:')
  ? 'text-destructive'
  : 'text-emerald-600';

function parseConfig(value: string): NotifyConfig {
  try {
    const parsed = JSON.parse(value || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

export const AccountNotifySettings = ({ account }: { account: PanelAccount }) => {
  const initial = useMemo(() => parseConfig(account.notify_config), [account.notify_config]);
  const [mode, setMode] = useState<NotifyMode>(account.notify_mode || 'global');
  const [config, setConfig] = useState<NotifyConfig>(initial);
  const [saveState, saveAction, saving] = useActionState(saveAccountNotifyAction, '');
  const [testState, testAction, testing] = useActionState(testAccountNotifyAction, '');
  const channel = config.channel || 'wecom';
  const needsUrl = channel !== 'telegram';
  const needsToken = channel === 'telegram' || channel === 'webhook';
  const needsChatId = channel === 'telegram';
  const supportsSecret = channel === 'dingtalk';

  useEffect(() => {
    setMode(account.notify_mode || 'global');
    setConfig(initial);
  }, [account.notify_mode, initial]);

  const updateConfig = (field: keyof NotifyConfig, value: string) => {
    setConfig(current => ({ ...current, [field]: value }));
  };

  return (
    <form className="w-full max-w-md space-y-2">
      <input type="hidden" name="account_id" value={account.id} />
      <Select name="notify_mode" value={mode} onChange={event => setMode(event.target.value as NotifyMode)}>
        <option value="global">跟随全局通知</option>
        <option value="custom">使用账号专属通道</option>
        <option value="disabled">静音，不发送通知</option>
      </Select>
      {mode === 'custom' && (
        <>
          <Select
            name="channel"
            value={channel}
            onChange={event => setConfig({ channel: event.target.value })}
          >
            {CHANNELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </Select>
          {needsUrl && (
            <Input
              name="url"
              value={config.url || ''}
              onChange={event => updateConfig('url', event.target.value)}
              placeholder={channel === 'serverchan' ? 'SendKey 或完整地址' : 'Webhook / 推送地址'}
              className="h-9 text-xs"
            />
          )}
          {supportsSecret && (
            <Input
              name="secret"
              value={config.secret || ''}
              onChange={event => updateConfig('secret', event.target.value)}
              placeholder="钉钉加签密钥，可选"
              className="h-9 text-xs"
            />
          )}
          {needsToken && (
            <Input
              name="token"
              value={config.token || ''}
              onChange={event => updateConfig('token', event.target.value)}
              placeholder={channel === 'telegram' ? 'Bot Token' : 'Bearer Token，可选'}
              className="h-9 text-xs"
            />
          )}
          {needsChatId && (
            <Input
              name="chat_id"
              value={config.chat_id || ''}
              onChange={event => updateConfig('chat_id', event.target.value)}
              placeholder="Chat ID"
              className="h-9 text-xs"
            />
          )}
        </>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="submit"
          formAction={saveAction}
          disabled={saving || testing}
          className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-60"
        >
          {saving ? '保存中…' : '保存推送设置'}
        </button>
        <button
          type="submit"
          formAction={testAction}
          disabled={saving || testing || mode === 'disabled'}
          className="rounded-md border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50"
        >
          {testing ? '发送中…' : '发送测试消息'}
        </button>
        {saveState && <span className={`text-xs ${resultClass(saveState)}`}>{saveState.replace(/^(ok|error):/, '')}</span>}
        {testState && <span className={`text-xs ${resultClass(testState)}`}>{testState.replace(/^(ok|error):/, '')}</span>}
      </div>
      <p className="text-xs text-muted-foreground">跟随全局会发送到管理员已启用的全部渠道；专属通道只发送到这里配置的一个渠道。</p>
    </form>
  );
};
