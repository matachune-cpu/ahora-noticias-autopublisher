
// an-deportes: inicio (fichas de clubes de Ahora Deportes; para quitar, borrar hasta "an-deportes: fin")
add_action( 'init', function () {
	register_term_meta( 'post_tag', 'an_escudo', array( 'type' => 'integer', 'single' => true, 'show_in_rest' => true ) );
	register_term_meta( 'post_tag', 'an_ficha', array( 'type' => 'string', 'single' => true, 'show_in_rest' => true ) );
} );

function an26_club_ficha_html() {
	if ( ! is_tag() ) {
		return '';
	}
	$term = get_queried_object();
	if ( ! $term || empty( $term->term_id ) ) {
		return '';
	}
	$rows   = json_decode( (string) get_term_meta( $term->term_id, 'an_ficha', true ), true );
	$escudo = (int) get_term_meta( $term->term_id, 'an_escudo', true );
	if ( empty( $rows ) && ! $escudo ) {
		return '';
	}
	$html = '<div class="an-ficha">';
	if ( $escudo ) {
		$html .= wp_get_attachment_image( $escudo, 'medium', false, array( 'class' => 'an-escudo', 'alt' => 'Escudo de ' . $term->name ) );
	}
	if ( is_array( $rows ) && $rows ) {
		$html .= '<table class="an-ficha-club">';
		foreach ( $rows as $row ) {
			if ( ! empty( $row[0] ) && ! empty( $row[1] ) ) {
				$html .= '<tr><th>' . esc_html( $row[0] ) . '</th><td>' . esc_html( $row[1] ) . '</td></tr>';
			}
		}
		$html .= '</table>';
	}
	$html .= '</div>';
	if ( $escudo ) {
		$cap = wp_get_attachment_caption( $escudo );
		if ( $cap ) {
			$html .= '<p class="an-escudo-credito">' . esc_html( $cap ) . '</p>';
		}
	}
	return $html;
}

function an26_deportes_subnav() {
	if ( ! is_category() ) {
		return '';
	}
	$cat     = get_queried_object();
	$parent  = get_category_by_slug( 'deportes' );
	if ( ! $cat || ! $parent || ( (int) $cat->term_id !== (int) $parent->term_id && (int) $cat->parent !== (int) $parent->term_id ) ) {
		return '';
	}
	$kids = get_categories( array( 'parent' => $parent->term_id, 'hide_empty' => false, 'orderby' => 'term_id' ) );
	if ( ! $kids ) {
		return '';
	}
	$html = '<nav class="an-subnav" aria-label="Ahora Deportes"><a href="' . esc_url( get_category_link( $parent ) ) . '"' . ( (int) $cat->term_id === (int) $parent->term_id ? ' class="is-current"' : '' ) . '>Todo</a>';
	foreach ( $kids as $k ) {
		$html .= '<a href="' . esc_url( get_category_link( $k ) ) . '"' . ( (int) $cat->term_id === (int) $k->term_id ? ' class="is-current"' : '' ) . '>' . esc_html( $k->name ) . '</a>';
	}
	return $html . '</nav>';
}
// an-deportes: fin
