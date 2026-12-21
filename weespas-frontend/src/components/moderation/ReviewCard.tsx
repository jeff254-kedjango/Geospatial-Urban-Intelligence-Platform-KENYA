// The review a moderation case is about — as anyone may read it on the storefront, with its verification basis
// (AC-C13-1) and its moderation state (AC-C13-2). Never the reviewer's identity (existing review attribution).
import React from 'react';
import type { ModeratedReview } from '../../api/reviewModeration';

interface Props {
  review: ModeratedReview;
  visible: boolean;
  underReview: boolean;
}

const ReviewCard: React.FC<Props> = ({ review, visible, underReview }) => {
  const stars = '★★★★★'.slice(0, review.rating) + '☆☆☆☆☆'.slice(0, 5 - review.rating);
  return (
    <article className="mod-review" data-testid="mod-review" data-review-id={review.id}>
      <div className="mod-review__head">
        <strong>{review.shop_name ?? 'Shop'}</strong>
        {underReview ? <span className="mod-chip mod-chip--review" data-testid="mod-review-state">Under review</span>
          : visible ? <span className="mod-chip mod-chip--visible" data-testid="mod-review-state">Shown</span>
            : <span className="mod-chip mod-chip--hidden" data-testid="mod-review-state">Hidden</span>}
      </div>
      <div className="mod-review__head">
        <span className="mod-review__stars" aria-label={`${review.rating} out of 5`}>{stars}</span>
        <span className={`st-review__basis${review.verified ? ' st-review__basis--verified' : ''}`}>
          {review.verified ? '✓ Verified purchase' : 'Not a verified purchase'}
        </span>
      </div>
      {review.body ? <p className="mod-review__body">{review.body}</p> : null}
    </article>
  );
};

export default ReviewCard;
