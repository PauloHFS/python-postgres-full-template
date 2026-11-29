import { describe, expect, it } from 'vitest'

import { allowedFields, can, canClass } from './engine'
import type { PolicyOut } from './types'

const basePolicy: PolicyOut = {
  actor: {
    id: 'user-1',
    role: 'member',
    org_id: 'org-1',
    org_role: 'admin',
  },
  rules: [
    {
      resource: 'user',
      action: 'update',
      fields: ['full_name'],
      when: {
        kind: 'eq',
        left: { kind: 'ref', scope: 'resource', attr: 'id' },
        right: { kind: 'ref', scope: 'actor', attr: 'id' },
      },
    },
    {
      resource: 'membership',
      action: 'create',
      fields: null,
      when: {
        kind: 'all',
        conds: [
          {
            kind: 'not',
            cond: {
              kind: 'eq',
              left: { kind: 'ref', scope: 'actor', attr: 'org_id' },
              right: { kind: 'lit', value: null },
            },
          },
          {
            kind: 'eq',
            left: { kind: 'ref', scope: 'resource', attr: 'org_id' },
            right: { kind: 'ref', scope: 'actor', attr: 'org_id' },
          },
          {
            kind: 'any',
            conds: [
              {
                kind: 'eq',
                left: { kind: 'ref', scope: 'actor', attr: 'org_role' },
                right: { kind: 'lit', value: 'owner' },
              },
              {
                kind: 'eq',
                left: { kind: 'ref', scope: 'actor', attr: 'org_role' },
                right: { kind: 'lit', value: 'admin' },
              },
            ],
          },
        ],
      },
    },
  ],
}

describe('permissions engine', () => {
  it('avalia deny-by-default quando policy é null', () => {
    expect(can(null, 'read', 'user', { id: 'user-1' })).toBe(false)
    expect(canClass(null, 'update', 'user')).toBe(false)
    expect(allowedFields(null, 'update', 'user', { id: 'user-1' })).toEqual(new Set())
  })

  it('valida regras ABAC por instância e campos liberados', () => {
    expect(canClass(basePolicy, 'update', 'user')).toBe(true)
    expect(can(basePolicy, 'update', 'user', { id: 'user-1' })).toBe(true)
    expect(can(basePolicy, 'update', 'user', { id: 'user-2' })).toBe(false)
    expect(allowedFields(basePolicy, 'update', 'user', { id: 'user-1' })).toEqual(
      new Set(['full_name']),
    )
  })

  it('valida regras multi-tenant usando org_id e org_role', () => {
    expect(can(basePolicy, 'create', 'membership', { org_id: 'org-1' })).toBe(true)
    expect(can(basePolicy, 'create', 'membership', { org_id: 'org-2' })).toBe(false)

    const memberPolicy: PolicyOut = {
      ...basePolicy,
      actor: { ...basePolicy.actor, org_role: 'member' },
    }
    expect(can(memberPolicy, 'create', 'membership', { org_id: 'org-1' })).toBe(false)
  })
})
