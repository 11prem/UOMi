import type { AppNotification, NotificationType } from '../../../domain/types';
import { targetOf } from '../../../features/notifications/model';
import { routeFromLink, setPendingRoute, takePendingRoute } from '../links';

describe('routeFromLink: only known screens open', () => {
  it.each([
    ['uomi://expense/12', '/expense/12'],
    ['uomi://payment/7', '/payment/7'],
    ['uomi://space/3', '/space/3'],
    ['uomi://space/3/settle', '/space/3/settle'],
    ['  uomi://expense/12  ', '/expense/12'],
    ['uomi://expense/12/', '/expense/12'],
    ['uomi://expense/12?from=push', '/expense/12'], // a query is dropped, never passed on
  ])('%s opens %s', (link, route) => expect(routeFromLink(link)).toBe(route));

  it.each([
    [null],
    [undefined],
    [''],
    ['https://evil.example/expense/12'], // another scheme
    ['http://expense/12'],
    ['uomi://'], // nothing named
    ['uomi://expense/abc'], // not an id
    ['uomi://expense/'],
    ['uomi://expense/12/edit'], // a real screen, but not one a push may open
    ['uomi://profile-edit'],
    ['uomi://welcome'],
    ['uomi://../../etc/passwd'],
    ['uomi://expense/12%2F..%2Fprofile'],
    ['uomi://expense/12345678901'], // more digits than any id has
    ['uomi://space/3/settle/extra'],
    ['javascript:alert(1)'],
  ])('%s opens nothing', (link) => expect(routeFromLink(link as string | null | undefined)).toBeNull());
});

describe('the link waiting for the next sign-in', () => {
  it('is handed out once', () => {
    setPendingRoute('/expense/9');
    expect(takePendingRoute()).toBe('/expense/9');
    expect(takePendingRoute()).toBeNull();
  });
});

// The same table as backend/tests/test_push_service.py LINKS: what the server puts in a push must open what a tap in the app opens.
describe('the server and the app agree on where each card leads', () => {
  const table: [NotificationType, string | null, string | null, string | null][] = [
    ['expense_share', '12', '3', 'uomi://expense/12'],
    ['share_rejected', '12', '3', 'uomi://expense/12'],
    ['share_accepted', '12', '3', 'uomi://expense/12'],
    ['payment_to_confirm', '7', '3', 'uomi://payment/7'],
    ['payment_answered', '7', '3', 'uomi://payment/7'],
    ['payment_reminder', '7', '3', 'uomi://payment/7'],
    ['reminder', null, '3', 'uomi://space/3/settle'],
    ['owed_reminder', null, '3', 'uomi://space/3'],
    ['space_added', null, '3', 'uomi://space/3'],
    ['space_deleted', null, null, null],
    ['space_deleted', null, '3', null],
    ['expense_share', null, '3', 'uomi://space/3'],
    ['payment_to_confirm', null, null, null],
    ['reminder', null, null, null],
  ];
  it.each(table)('%s (ref %s, space %s) -> %s', (type, refId, spaceId, link) => {
    const card: AppNotification = { id: '1', userId: 'u', type, message: 'm', spaceId, spaceName: null, refId, needsAnswer: false, read: false, createdAt: 0 };
    expect(routeFromLink(link)).toBe(targetOf(card));
  });
});
