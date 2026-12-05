"""Parent-reviewed rewards. Mutations run inside Workflow.execute's transaction."""
from copy import deepcopy
from uuid import uuid4


class RewardRequestsMixin:
    def request_reward(self, payload):
        from .workflow import integer, text

        child = self.child(payload.get('child_id'))
        item = self.store._get_item(text(payload.get('item_id')))
        if not item.active:
            raise ValueError('reward_inactive')
        price = integer(item.price)
        if child.points < price:
            raise ValueError('insufficient_points')
        requests = self.data.setdefault('reward_requests', {})
        if any(r['child_id'] == child.id and r['item_id'] == item.id
               and r['status'] == 'awaiting_approval' for r in requests.values()):
            raise ValueError('reward_request_already_pending')
        identifier = str(uuid4())
        request = dict(id=identifier, child_id=child.id, item_id=item.id,
                       title=item.title, price=price, icon=item.icon,
                       image=getattr(item, 'image', ''), image_key=getattr(item, 'image_key', ''),
                       status='awaiting_approval', revision=1,
                       submitted_at=self.now().isoformat(), submitted_actor_id=payload.get('actor_id'),
                       reviewed_at=None, reviewed_parent_id=None, reviewed_parent_name=None)
        requests[identifier] = request
        return deepcopy(request)

    def review_reward(self, payload):
        from .storage import Purchase
        from .workflow import integer, parent_metadata, text

        parent = parent_metadata(payload, 'reviewed')
        identifier = text(payload.get('id'))
        request = self.data.setdefault('reward_requests', {}).get(identifier)
        if request is None:
            raise ValueError('reward_request_not_found')
        if integer(payload.get('revision'), 1) != request['revision']:
            raise ValueError('revision_conflict')
        if request['status'] != 'awaiting_approval':
            raise ValueError('reward_request_already_reviewed')
        decision = payload.get('decision')
        if decision not in ('approve', 'reject'):
            raise ValueError('invalid_decision')
        child = self.child(request['child_id'])
        item = next((i for i in self.store.items if i.id == request['item_id']), None)
        if decision == 'approve' and (item is None or not item.active or item.price != request['price']):
            decision = 'reject'
            request['rejection_reason'] = 'reward_changed_request_again'
        if decision == 'approve' and child.points < request['price']:
            raise ValueError('insufficient_points')
        key = 'reward_request:' + identifier
        if key in self.data['ledger']:
            raise ValueError('reward_request_ledger_conflict')
        at = self.now().isoformat()
        request.update(parent, status='approved' if decision == 'approve' else 'rejected',
                       revision=request['revision'] + 1, reviewed_at=at,
                       reviewed_actor_id=payload.get('actor_id'))
        if decision == 'approve':
            before = child.points
            child.points -= request['price']
            purchase = Purchase(id=str(uuid4()), child_id=child.id, item_id=request['item_id'],
                                title=request['title'], price=request['price'],
                                icon=request['icon'], image=request['image'], ts=at, child_name=child.name)
            self.store.purchases.append(purchase)
            request['purchase_id'] = purchase.id
            self.data['ledger'][key] = dict(kind='reward_purchase', reward_request_id=identifier,
                request_revision=request['revision'], child_id=child.id, item_id=request['item_id'],
                title=request['title'], price=request['price'], points=-request['price'],
                before=before, after=child.points, purchase_id=purchase.id, at=at,
                actor=payload.get('actor_id'), approved_parent_id=parent['reviewed_parent_id'],
                approved_parent_name=parent['reviewed_parent_name'])
            actions = deepcopy(getattr(item, 'actions', []) or [])
            if actions:
                self.data.setdefault('reward_action_dispatches', {})[identifier] = dict(
                    actions=actions, claimed_at=None)
        return deepcopy(request)
